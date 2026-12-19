"""
main.py — V6.0 投資研究與家庭資產風險保護輔助系統 FastAPI 入口
"""

from __future__ import annotations
import os
import sys
import concurrent.futures
from typing import Any, Dict, List, Optional
from fastapi import FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

# 確保專案根目錄與 backend/ 在 sys.path 中
_BACKEND_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if _BACKEND_DIR not in sys.path:
    sys.path.insert(0, _BACKEND_DIR)

from app.core.backtest import run_walk_forward_backtest
from app.core.granville_engine import (
    RULE_DEFINITIONS,
    SUPPORTED_MA_WINDOWS,
    evaluate_granville_signals_timeline,
)
from app.core.granville_backtest import run_granville_full_backtest
from app.core.adaptive_strategy_engine import evaluate_adaptive_strategy_timeline
from app.core.walkforward_backtest import (
    run_perturbation_check,
    run_v8_walkforward_backtest,
)
from app.core.portfolio_risk_v8 import (
    DEFAULT_TSMC_CONCENTRATION_WARNING_PCT,
    evaluate_three_layer_risk_audit,
)
from app.core.trade_plan_risk import build_signal_trade_and_risk_plan
from app.core.global_market_monitor import build_cross_market_dashboard
from app.core.household_risk import (
    DEFAULT_FEE_SCHEDULE,
    DEFAULT_TRANCHE_SPECS,
    OFFICIAL_ETF_CONSTITUENTS,
    compute_portfolio_lookthrough,
)
from app.core.indicators import DataQualityError
from app.core.market_time import build_provenance_envelope
from app.core.scoring import MODEL_VERSION
from app.services.ai_agent import generate_ai_investment_report
from app.services.allocation_service import (
    ALLOWED_MODES,
    ALLOWED_STRATEGIES,
    GLOBAL_TRANCHE_LEDGER,
    AllocationValidationError,
    execute_allocation_calculation,
)
from app.services.data_fetcher import (
    DEFAULT_WATCHLIST,
    STOCK_CACHE_TTL,
    STOCK_META,
    STOCK_NAMES,
    clear_all_caches,
    fetch_market_sentiment,
    fetch_twse_institutional_details,
    fetch_via_yahoo_api,
    get_stock_analysis,
    validate_ticker_symbol,
)

app = FastAPI(
    title="AI 投資研究與家庭風險保護輔助系統 API",
    version="6.0.0",
    description="可追溯資料來源、保護家庭緊急預備金底線、辨識 ETF 穿透集中度風險之投資研究輔助工具",
)


# ── 安全標頭與快取控制 Middleware (Section 七.4) ──────────────────────
@app.middleware("http")
async def security_headers_middleware(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=(), payment=()"
    response.headers["Strict-Transport-Security"] = "max-age=63072000; includeSubDomains; preload"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; "
        "script-src 'self' https://cdn.jsdelivr.net; "
        "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
        "font-src 'self' https://fonts.gstatic.com; "
        "img-src 'self' data:; "
        "connect-src 'self'; "
        "frame-ancestors 'none'; "
        "base-uri 'self'; "
        "form-action 'self'"
    )
    # 涉及個人風險設定、試算與階段狀態之 API 一律禁止公開快取
    if any(p in request.url.path for p in ("/allocation", "/exposure", "/tranches", "/granville/risk-check", "/v8/risk-audit")):
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, private"
    return response


# ── 統一錯誤契約處理器 (Section 五.2, 五.3) ──────────────────────────
@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    errs = exc.errors()
    msg_parts = []
    for e in errs:
        loc = ".".join(str(x) for x in e.get("loc", []))
        msg_parts.append(f"{loc}: {e.get('msg', '格式不合法')}")
    return JSONResponse(
        status_code=422,
        content={
            "success": False,
            "error_code": "REQUEST_VALIDATION_ERROR",
            "message": f"輸入參數驗證失敗（{'; '.join(msg_parts)}）",
            "detail": errs,
        },
    )


@app.exception_handler(AllocationValidationError)
async def allocation_error_handler(request: Request, exc: AllocationValidationError):
    return JSONResponse(
        status_code=exc.status_code,
        content={
            "success": False,
            "error_code": exc.code,
            "message": exc.message,
            "detail": exc.message,
        },
    )


@app.exception_handler(DataQualityError)
async def data_quality_error_handler(request: Request, exc: DataQualityError):
    return JSONResponse(
        status_code=422,
        content={
            "success": False,
            "error_code": exc.code,
            "message": exc.message,
            "detail": exc.message,
        },
    )


# ── Pydantic Request Schemas (私人財務與持股資料僅透過 POST Body 傳遞，不放 URL) ──
class AllocationRequestBody(BaseModel):
    budget: float = Field(default=15000.0)
    mode: str = Field(default="single")
    strategy: str = Field(default="single_target")
    ticker: str = Field(default="2330.TW")
    confirmed_cash_twd: Optional[float] = Field(default=None)
    cash_as_of_date: Optional[str] = Field(default="2026-11-05")
    unsettled_commitments_twd: float = Field(default=0.0, ge=0.0)
    other_reserves_twd: float = Field(default=0.0, ge=0.0)
    emergency_fund_floor_twd: float = Field(default=450000.0, ge=0.0)
    total_investment_budget_cap_twd: float = Field(default=100000.0, ge=0.0)
    tranche_id: Optional[str] = Field(default=None)
    enforce_household_gate: bool = Field(default=True)
    holdings: Optional[Dict[str, int]] = Field(default=None)
    concentration_policy: Optional[Dict[str, float]] = Field(default=None)
    fee_schedule: Optional[Dict[str, Any]] = Field(default=None)


class ExposureRequestBody(BaseModel):
    holdings: Optional[Dict[str, int]] = Field(default=None)
    confirmed_cash_twd: Optional[float] = Field(default=None)
    other_confirmed_assets_twd: Optional[float] = Field(default=None)
    rounding_mode: str = Field(default="per_holding_floor")
    concentration_policy: Optional[Dict[str, float]] = Field(default=None)
    custom_prices: Optional[Dict[str, float]] = Field(default=None)


class TrancheConfirmRequestBody(BaseModel):
    tranche_id: str
    executed_amount_twd: int
    expected_version: int
    idempotency_key: str
    confirmed_cash_twd: Optional[float] = None
    unsettled_commitments_twd: float = 0.0
    other_reserves_twd: float = 0.0
    note: str = ""


class TrancheModifyRequestBody(BaseModel):
    tranche_id: str
    action: str  # DEFER | REDUCE | CANCEL | AMEND | RESTORE
    expected_version: int
    new_amount_twd: Optional[int] = None
    reason: str = ""


# ── API Routes ──────────────────────────────────────────────────────

@app.get("/api/watchlist")
@app.get("/api/v1/watchlist")
@app.get("/watchlist")
def get_watchlist_overview(
    tickers: Optional[str] = Query(None),
    force_refresh: bool = Query(False),
):
    if force_refresh:
        clear_all_caches()

    if tickers:
        try:
            target_list = [validate_ticker_symbol(t) for t in tickers.split(",") if t.strip()]
        except ValueError as e:
            raise AllocationValidationError("INVALID_TICKER", str(e), status_code=400)
    else:
        target_list = DEFAULT_WATCHLIST

    sentiment = fetch_market_sentiment(force_refresh=force_refresh)

    def fetch_one(sym: str):
        data = get_stock_analysis(sym, include_sentiment=True, force_refresh=force_refresh)
        if not data:
            return sym, None
        summary = {k: v for k, v in data.items() if k != "history"}
        return sym, summary

    results_map: Dict[str, Any] = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as executor:
        futures = [executor.submit(fetch_one, sym) for sym in target_list]
        for f in concurrent.futures.as_completed(futures):
            sym, data = f.result()
            if data:
                results_map[sym] = data

    ordered_items = [results_map[sym] for sym in target_list if sym in results_map]
    snapshot_ts = ordered_items[0]["provenance"]["cached_at"] if ordered_items else None

    return {
        "success": True,
        "api_version": "6.0.0",
        "model_version": MODEL_VERSION,
        "global_snapshot_at": snapshot_ts,
        "watchlist": ordered_items,
        "sentiment_data": sentiment,
    }


@app.get("/api/stock/{ticker}")
@app.get("/api/v1/stock/{ticker}")
@app.get("/stock/{ticker}")
def read_stock_data(
    ticker: str = "2330.TW",
    force_refresh: bool = Query(False),
):
    try:
        clean_ticker = validate_ticker_symbol(ticker)
    except ValueError as e:
        return JSONResponse(
            status_code=400,
            content={
                "success": False,
                "error_code": "INVALID_TICKER_FORMAT",
                "message": str(e),
                "detail": str(e),
            },
        )

    data = get_stock_analysis(clean_ticker, include_sentiment=True, force_refresh=force_refresh)
    if not data:
        return JSONResponse(
            status_code=404,
            content={
                "success": False,
                "error_code": "STOCK_DATA_NOT_FOUND",
                "message": f"無法獲取標的 {clean_ticker} 之有效市場行情，請確認代碼是否正確或稍後再試",
                "detail": f"Ticker {clean_ticker} not found or empty upstream data",
            },
        )

    ai_report = generate_ai_investment_report(data)
    return {
        "success": True,
        "api_version": "6.0.0",
        "model_version": MODEL_VERSION,
        "data": data,
        "ai_report": ai_report,
    }


@app.get("/api/allocation")
@app.get("/api/v1/allocation")
@app.get("/allocation")
def get_allocation_advice_get(
    budget: str = Query("15000"),
    mode: str = Query("single"),
    strategy: str = Query("single_target"),
    ticker: str = Query("2330.TW"),
    confirmed_cash: Optional[float] = Query(None),
    other_reserves: float = Query(0.0),
    unsettled_commitments: float = Query(0.0),
    min_commission_twd: Optional[int] = Query(None),
    slippage_bps: Optional[float] = Query(None),
):
    fee_override: Dict[str, Any] = {}
    if min_commission_twd is not None:
        fee_override["min_commission_twd"] = min_commission_twd
    if slippage_bps is not None:
        fee_override["slippage_bps"] = slippage_bps

    return execute_allocation_calculation(
        budget=budget,
        mode=mode,
        strategy=strategy,
        ticker=ticker,
        confirmed_cash_twd=confirmed_cash,
        other_reserves_twd=other_reserves,
        unsettled_commitments_twd=unsettled_commitments,
        enforce_household_gate=(confirmed_cash is not None),
        fee_schedule=fee_override if fee_override else None,
    )


@app.post("/api/v1/allocation")
@app.post("/api/allocation")
def post_allocation_advice(body: AllocationRequestBody):
    return execute_allocation_calculation(
        budget=body.budget,
        mode=body.mode,
        strategy=body.strategy,
        ticker=body.ticker,
        confirmed_cash_twd=body.confirmed_cash_twd,
        cash_as_of_date=body.cash_as_of_date,
        unsettled_commitments_twd=body.unsettled_commitments_twd,
        other_reserves_twd=body.other_reserves_twd,
        emergency_fund_floor_twd=body.emergency_fund_floor_twd,
        total_investment_budget_cap_twd=body.total_investment_budget_cap_twd,
        tranche_id=body.tranche_id,
        enforce_household_gate=body.enforce_household_gate,
        holdings=body.holdings,
        concentration_policy=body.concentration_policy,
        fee_schedule=body.fee_schedule,
    )


@app.post("/api/v1/exposure")
def post_portfolio_exposure(body: ExposureRequestBody):
    if body.rounding_mode not in ("per_holding_floor", "exact_sum_half_up"):
        raise AllocationValidationError("INVALID_ROUNDING_MODE", f"不支援的取整規則：{body.rounding_mode}")

    prices: Dict[str, float] = {}
    if body.custom_prices:
        prices = {k.replace(".TW", ""): float(v) for k, v in body.custom_prices.items()}
    else:
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as executor:
            f_map = {executor.submit(get_stock_analysis, sym, "6mo", False): sym for sym in DEFAULT_WATCHLIST}
            for fut in concurrent.futures.as_completed(f_map):
                res = fut.result()
                if res:
                    prices[res["code"]] = res["current_price"]

    result = compute_portfolio_lookthrough(
        holdings=body.holdings,
        prices=prices,
        confirmed_cash=body.confirmed_cash_twd,
        other_confirmed_assets=body.other_confirmed_assets_twd,
        rounding_mode=body.rounding_mode,
        concentration_policy=body.concentration_policy,
    )
    return {
        "success": True,
        "api_version": "6.0.0",
        "exposure": result,
    }


@app.get("/api/v1/tranches")
def get_tranches_state():
    return {
        "success": True,
        "api_version": "6.0.0",
        "ledger": GLOBAL_TRANCHE_LEDGER.get_summary(),
    }


@app.post("/api/v1/tranches/confirm")
def confirm_tranche_execution_api(body: TrancheConfirmRequestBody):
    ok, status_code, payload = GLOBAL_TRANCHE_LEDGER.confirm_execution(
        tranche_id=body.tranche_id,
        executed_amount_twd=body.executed_amount_twd,
        expected_version=body.expected_version,
        idempotency_key=body.idempotency_key,
        confirmed_cash_twd=body.confirmed_cash_twd,
        unsettled_commitments_twd=body.unsettled_commitments_twd,
        other_reserves_twd=body.other_reserves_twd,
        note=body.note,
    )
    return JSONResponse(status_code=status_code, content={"success": ok, **payload})


@app.post("/api/v1/tranches/modify")
def modify_tranche_api(body: TrancheModifyRequestBody):
    ok, status_code, payload = GLOBAL_TRANCHE_LEDGER.modify_tranche(
        tranche_id=body.tranche_id,
        action=body.action,
        expected_version=body.expected_version,
        new_amount_twd=body.new_amount_twd,
        reason=body.reason,
    )
    return JSONResponse(status_code=status_code, content={"success": ok, **payload})


@app.post("/api/v1/tranches/reset")
def reset_tranches_api():
    GLOBAL_TRANCHE_LEDGER.reset()
    return {"success": True, "ledger": GLOBAL_TRANCHE_LEDGER.get_summary()}


@app.get("/api/v1/backtest/{ticker}")
def get_backtest_report(
    ticker: str = "2330.TW",
    initial_cash_twd: int = Query(550000, ge=450000, le=50000000),
    emergency_floor_twd: int = Query(450000, ge=0, le=50000000),
    slippage_bps: int = Query(10, ge=0, le=200),
    min_commission_twd: int = Query(1, ge=1, le=100),
):
    clean_ticker = validate_ticker_symbol(ticker)
    raw = fetch_via_yahoo_api(clean_ticker)
    if not raw or not raw.get("records"):
        return JSONResponse(
            status_code=404,
            content={"success": False, "error_code": "BACKTEST_DATA_NOT_FOUND", "message": f"無法取得 {clean_ticker} 歷史序列"},
        )
    fs = {
        **DEFAULT_FEE_SCHEDULE,
        "slippage_bps": slippage_bps,
        "min_commission_twd": min_commission_twd,
    }
    report = run_walk_forward_backtest(
        ticker_code=clean_ticker,
        records=raw["records"],
        initial_cash_twd=initial_cash_twd,
        emergency_floor_twd=emergency_floor_twd,
        fee_schedule=fs,
    )
    return {"success": True, "api_version": "6.0.0", "backtest": report}


@app.get("/api/v1/methodology")
def get_methodology_spec():
    return {
        "success": True,
        "api_version": "6.0.0",
        "model_version": MODEL_VERSION,
        "positioning": "研究與家庭資產配置輔助工具（非自動交易系統、非獲利保證）",
        "indicators_spec": {
            "ma_20": "排序後最後 20 個有效交易日收盤價算術平均（月線），先以原始精度算乖離，顯示時四捨五入至小數點後2位。",
            "ma_50": "排序後最後 50 個有效交易日收盤價算術平均（明確命名為 50日均線）。",
            "ma_60": "排序後最後 60 個有效交易日收盤價算術平均（明確定義為 60日季線）。",
            "ma_120": "排序後最後 120 個有效交易日收盤價算術平均（半年線）。",
            "ma_200": "排序後最後 200 個有效交易日收盤價算術平均（年線，葛蘭碧八大法則預設均線，惟不宣稱 200 日適合所有標的）。",
            "ma_slope": "Slope(N, k) = (MA_N(t) / MA_N(t-k) - 1) * 100%，預設 k = 5 個交易日。",
            "dynamic_bias": "方法A：過去 252 個交易日滾動百分位數 (P5 / P95)；方法B：ATR14 標準化乖離 (Close - MA_N) / ATR14。",
            "granville_8_rules": RULE_DEFINITIONS,
            "wilder_rsi14": "前 14 筆價格變動算術平均作為種子，後續採 Wilder 平滑 (13/14 + 1/14)。全漲=100、全跌=0、全平=50(中性非買點)、少於15筆=INSUFFICIENT_DATA。",
            "bollinger_20_2": "20個有效交易日均線加減 2 倍樣本標準差 (ddof=1)。",
        },
        "volume_reconciliation_spec": {
            "2330_2026_11_05": {
                "yahoo_volume_shares": 41159867,
                "twse_after_hours_fixed_price_BFT41U_shares": 148000,
                "twse_after_hours_odd_lot_TWT53U_shares": 278278,
                "twse_block_trade_BFIAUU_shares": 3589000,
                "twse_stock_day_official_total_shares": 45175145,
                "exact_reconciliation_diff": 0,
            },
            "0050_2026_11_05": {
                "yahoo_volume_shares": 485829879,
                "twse_after_hours_fixed_price_BFT41U_shares": 1156000,
                "twse_after_hours_odd_lot_TWT53U_shares": 513651,
                "twse_stock_day_official_total_shares": 487502467,
            },
        },
        "fee_schedule": DEFAULT_FEE_SCHEDULE,
        "tranche_specs": DEFAULT_TRANCHE_SPECS,
        "etf_constituents_sources": OFFICIAL_ETF_CONSTITUENTS,
    }


class GranvilleRiskCheckBody(BaseModel):
    ticker: str = Field(default="2330.TW")
    ma_window: int = Field(default=200, ge=5, le=250)
    slope_lookback_k: int = Field(default=5, ge=1, le=30)
    slope_flat_threshold_pct: float = Field(default=0.15, ge=0.0, le=5.0)
    breakout_confirm_days: int = Field(default=3, ge=1, le=10)
    min_breakout_pct: float = Field(default=0.30, ge=0.0, le=5.0)
    atr_stop_mult: float = Field(default=2.0, ge=0.5, le=10.0)
    planned_budget_twd: float = Field(default=15000.0, ge=0.0, le=50000000.0)
    confirmed_cash_twd: Optional[float] = Field(default=None)
    cash_as_of_date: Optional[str] = Field(default="2026-11-05")
    unsettled_commitments_twd: float = Field(default=0.0, ge=0.0)
    other_reserves_twd: float = Field(default=0.0, ge=0.0)
    emergency_fund_floor_twd: float = Field(default=450000.0, ge=0.0)
    monthly_essential_expense_twd: float = Field(default=50000.0, ge=0.0)
    total_investment_budget_cap_twd: float = Field(default=100000.0, ge=0.0)
    holdings: Optional[Dict[str, int]] = Field(default=None)
    concentration_policy: Optional[Dict[str, float]] = Field(default=None)
    fee_schedule: Optional[Dict[str, Any]] = Field(default=None)


@app.get("/api/v1/granville/backtest/{ticker}")
def get_granville_backtest_api(
    ticker: str = "2330.TW",
    ma_window: int = Query(200, ge=5, le=250),
    holding_days: int = Query(20, ge=3, le=120),
    slippage_bps: int = Query(10, ge=0, le=200),
    min_commission_twd: int = Query(1, ge=1, le=100),
    force_refresh: bool = Query(False),
):
    try:
        clean_ticker = validate_ticker_symbol(ticker)
    except ValueError as e:
        return JSONResponse(status_code=400, content={"success": False, "error_code": "INVALID_TICKER", "message": str(e)})

    raw = fetch_via_yahoo_api(clean_ticker, use_cache=not force_refresh, force_refresh=force_refresh, range_str="5y")
    if not raw or not raw.get("records"):
        return JSONResponse(
            status_code=404,
            content={"success": False, "error_code": "STOCK_DATA_NOT_FOUND", "message": f"無法取得 {clean_ticker} 長期歷史序列"},
        )

    fs = {
        **DEFAULT_FEE_SCHEDULE,
        "slippage_bps": slippage_bps,
        "min_commission_twd": min_commission_twd,
    }
    bt_report = run_granville_full_backtest(
        ticker_code=clean_ticker,
        records=raw["records"],
        primary_ma_window=ma_window,
        holding_horizon_days=holding_days,
        fee_schedule=fs,
    )
    return {
        "success": True,
        "api_version": "6.0.0",
        "granville_backtest": bt_report,
    }


@app.get("/api/v1/granville/{ticker}")
def get_granville_analysis_api(
    ticker: str = "2330.TW",
    ma_window: int = Query(200, ge=5, le=250),
    slope_lookback_k: int = Query(5, ge=1, le=30),
    slope_flat_threshold_pct: float = Query(0.15, ge=0.0, le=5.0),
    breakout_confirm_days: int = Query(3, ge=1, le=10),
    min_breakout_pct: float = Query(0.30, ge=0.0, le=5.0),
    atr_stop_mult: float = Query(2.0, ge=0.5, le=10.0),
    force_refresh: bool = Query(False),
):
    try:
        clean_ticker = validate_ticker_symbol(ticker)
    except ValueError as e:
        return JSONResponse(status_code=400, content={"success": False, "error_code": "INVALID_TICKER", "message": str(e)})

    raw = fetch_via_yahoo_api(clean_ticker, use_cache=not force_refresh, force_refresh=force_refresh, range_str="5y")
    if not raw or not raw.get("records"):
        return JSONResponse(
            status_code=404,
            content={"success": False, "error_code": "STOCK_DATA_NOT_FOUND", "message": f"無法取得 {clean_ticker} 歷史序列"},
        )

    code = clean_ticker.replace(".TW", "").replace(".TWO", "")
    name = STOCK_NAMES.get(code, code)
    meta_info = STOCK_META.get(code, {"type": "etf" if code.startswith("00") else "stock", "category": "台股標的", "tag": "觀察標的"})

    granville_snap = evaluate_granville_signals_timeline(
        records=raw["records"],
        ma_window=ma_window,
        slope_lookback_k=slope_lookback_k,
        slope_flat_threshold_pct=slope_flat_threshold_pct,
        breakout_confirm_days=breakout_confirm_days,
        min_breakout_pct=min_breakout_pct,
    )

    provenance = build_provenance_envelope(
        symbol=clean_ticker,
        as_of_date=granville_snap["as_of_date"],
        market_ts=raw.get("market_ts"),
        fetched_at_ts=raw["fetched_at_ts"],
        cached_at_ts=raw["cached_at_ts"],
        cache_ttl_sec=STOCK_CACHE_TTL,
        data_quality_status="OK",
        is_meta_appended=raw.get("is_meta_appended", False),
    )

    trade_plan = build_signal_trade_and_risk_plan(
        ticker_code=code,
        ticker_name=name,
        asset_type=meta_info.get("type", "stock"),
        records=raw["records"],
        granville_snapshot=granville_snap,
        atr_stop_mult=atr_stop_mult,
        ledger=GLOBAL_TRANCHE_LEDGER,
    )

    return {
        "success": True,
        "api_version": "6.0.0",
        "ticker": clean_ticker,
        "code": code,
        "name": name,
        "asset_type": meta_info.get("type", "stock"),
        "provenance": provenance,
        "granville": granville_snap,
        "trade_plan": trade_plan,
    }


@app.post("/api/v1/granville/risk-check")
def post_granville_risk_check_api(body: GranvilleRiskCheckBody):
    try:
        clean_ticker = validate_ticker_symbol(body.ticker)
    except ValueError as e:
        raise AllocationValidationError("INVALID_TICKER", str(e), status_code=400)

    raw = fetch_via_yahoo_api(clean_ticker, use_cache=True, range_str="5y")
    if not raw or not raw.get("records"):
        raise AllocationValidationError("STOCK_DATA_NOT_FOUND", f"無法取得 {clean_ticker} 行情資料", status_code=404)

    code = clean_ticker.replace(".TW", "").replace(".TWO", "")
    name = STOCK_NAMES.get(code, code)
    meta_info = STOCK_META.get(code, {"type": "etf" if code.startswith("00") else "stock"})

    granville_snap = evaluate_granville_signals_timeline(
        records=raw["records"],
        ma_window=body.ma_window,
        slope_lookback_k=body.slope_lookback_k,
        slope_flat_threshold_pct=body.slope_flat_threshold_pct,
        breakout_confirm_days=body.breakout_confirm_days,
        min_breakout_pct=body.min_breakout_pct,
    )

    # 並行取得預設觀察清單最新收盤價供 ETF 穿透與持股總市值計算
    prices_map: Dict[str, float] = {code: float(raw["records"][-1]["Close"])}
    if body.holdings:
        for h_code in body.holdings:
            c_clean = h_code.replace(".TW", "").strip()
            if c_clean not in prices_map:
                h_raw = fetch_via_yahoo_api(f"{c_clean}.TW", use_cache=True, range_str="6mo")
                if h_raw and h_raw.get("records"):
                    prices_map[c_clean] = float(h_raw["records"][-1]["Close"])

    trade_plan = build_signal_trade_and_risk_plan(
        ticker_code=code,
        ticker_name=name,
        asset_type=meta_info.get("type", "stock"),
        records=raw["records"],
        granville_snapshot=granville_snap,
        atr_stop_mult=body.atr_stop_mult,
        planned_budget_twd=body.planned_budget_twd,
        confirmed_cash_twd=body.confirmed_cash_twd,
        cash_as_of_date=body.cash_as_of_date,
        unsettled_commitments_twd=body.unsettled_commitments_twd,
        other_reserves_twd=body.other_reserves_twd,
        emergency_fund_floor_twd=body.emergency_fund_floor_twd,
        monthly_essential_expense_twd=body.monthly_essential_expense_twd,
        total_investment_budget_cap_twd=body.total_investment_budget_cap_twd,
        holdings=body.holdings,
        concentration_policy=body.concentration_policy,
        fee_schedule=body.fee_schedule,
        ledger=GLOBAL_TRANCHE_LEDGER,
        all_prices_map=prices_map,
    )

    return {
        "success": True,
        "api_version": "6.0.0",
        "ticker": clean_ticker,
        "granville": granville_snap,
        "trade_plan": trade_plan,
    }


@app.get("/api/v1/global-markets")
def get_global_markets_monitor_api(force_refresh: bool = Query(False)):
    dashboard = build_cross_market_dashboard(
        fetch_yahoo_fn=fetch_via_yahoo_api,
        fetch_twse_inst_fn=fetch_twse_institutional_details,
        force_refresh=force_refresh,
    )
    return {
        "success": True,
        "api_version": "6.0.0",
        "global_markets": dashboard,
    }


# ── V8.0 市場體制自適應買賣邏輯、滾動步進回測與三層風險檢核 API ───────────────
class V8RiskAuditRequestBody(BaseModel):
    ticker: str = Field(default="2330.TW")
    entry_price: Optional[float] = Field(default=None, gt=0.0)
    stop_loss_price: Optional[float] = Field(default=None, gt=0.0)
    atr14: Optional[float] = Field(default=None, ge=0.0)
    atr_stop_mult: float = Field(default=2.0, ge=0.5, le=10.0)
    # 第一層：家庭 45 萬安全底線
    confirmed_cash_twd: Optional[float] = Field(default=None)
    cash_as_of_date: Optional[str] = Field(default="2026-11-05")
    unsettled_commitments_twd: float = Field(default=0.0, ge=0.0)
    other_reserves_twd: float = Field(default=0.0, ge=0.0)
    emergency_fund_floor_twd: float = Field(default=450000.0, ge=0.0)
    monthly_essential_expense_twd: float = Field(default=50000.0, ge=0.0)
    total_investment_budget_cap_twd: float = Field(default=100000.0, ge=0.0)
    requested_budget_twd: Optional[float] = Field(default=None, ge=0.0)
    tranche_id: Optional[str] = Field(default=None)
    # 第二層：ATR 風險預算動態倉位
    portfolio_equity_twd: Optional[float] = Field(default=None, gt=0.0)
    risk_per_trade_pct: float = Field(default=1.5, gt=0.0, le=20.0)
    # 第三層：組合回撤熔斷與 2330 穿透集中度
    current_drawdown_pct: Optional[float] = Field(default=None)
    portfolio_peak_equity_twd: Optional[float] = Field(default=None, gt=0.0)
    holdings: Optional[Dict[str, int]] = Field(default=None)
    custom_prices: Optional[Dict[str, float]] = Field(default=None)
    concentration_policy: Optional[Dict[str, float]] = Field(default=None)
    tsmc_warning_threshold_pct: float = Field(default=DEFAULT_TSMC_CONCENTRATION_WARNING_PCT, gt=0.0, le=100.0)
    fee_schedule: Optional[Dict[str, Any]] = Field(default=None)


@app.get("/api/v1/v8/strategy/{ticker}")
def get_v8_adaptive_strategy_api(
    ticker: str = "2330.TW",
    atr_stop_mult: float = Query(2.0, ge=0.5, le=10.0),
    chandelier_activation_mult: float = Query(1.5, ge=0.5, le=10.0),
    chandelier_trail_mult: float = Query(2.5, ge=0.5, le=10.0),
    include_daily_signals: bool = Query(False),
    force_refresh: bool = Query(False),
):
    try:
        clean_ticker = validate_ticker_symbol(ticker)
    except ValueError as e:
        return JSONResponse(status_code=400, content={"success": False, "error_code": "INVALID_TICKER", "message": str(e)})

    raw = fetch_via_yahoo_api(clean_ticker, use_cache=not force_refresh, force_refresh=force_refresh, range_str="5y")
    if not raw or not raw.get("records"):
        return JSONResponse(
            status_code=404,
            content={"success": False, "error_code": "STOCK_DATA_NOT_FOUND", "message": f"無法取得 {clean_ticker} 歷史序列"},
        )

    code = clean_ticker.replace(".TW", "").replace(".TWO", "")
    name = STOCK_NAMES.get(code, code)
    meta_info = STOCK_META.get(code, {"type": "etf" if code.startswith("00") else "stock"})

    strategy = evaluate_adaptive_strategy_timeline(
        records=raw["records"],
        ticker_code=code,
        asset_type=meta_info.get("type"),
        atr_stop_mult=atr_stop_mult,
        chandelier_activation_mult=chandelier_activation_mult,
        chandelier_trail_mult=chandelier_trail_mult,
    )
    if not include_daily_signals:
        strategy = {k: v for k, v in strategy.items() if k != "daily_signals"}
        strategy["recent_signals"] = []
    else:
        strategy["recent_signals"] = strategy["daily_signals"][-60:]

    provenance = build_provenance_envelope(
        symbol=clean_ticker,
        as_of_date=strategy["as_of_date"],
        market_ts=raw.get("market_ts"),
        fetched_at_ts=raw["fetched_at_ts"],
        cached_at_ts=raw["cached_at_ts"],
        cache_ttl_sec=STOCK_CACHE_TTL,
        data_quality_status="OK",
        is_meta_appended=raw.get("is_meta_appended", False),
    )

    return {
        "success": True,
        "api_version": "8.0.0",
        "ticker": clean_ticker,
        "code": code,
        "name": name,
        "provenance": provenance,
        "strategy": strategy,
    }


@app.get("/api/v1/v8/walkforward/{ticker}")
def get_v8_walkforward_api(
    ticker: str = "2330.TW",
    warmup_days: int = Query(252, ge=60, le=756),
    test_days: int = Query(126, ge=20, le=504),
    step_days: int = Query(126, ge=20, le=504),
    atr_stop_mult: float = Query(2.0, ge=0.5, le=10.0),
    slippage_bps: int = Query(10, ge=0, le=200),
    min_commission_twd: int = Query(1, ge=1, le=100),
    include_perturbation: bool = Query(True),
    force_refresh: bool = Query(False),
):
    try:
        clean_ticker = validate_ticker_symbol(ticker)
    except ValueError as e:
        return JSONResponse(status_code=400, content={"success": False, "error_code": "INVALID_TICKER", "message": str(e)})

    raw = fetch_via_yahoo_api(clean_ticker, use_cache=not force_refresh, force_refresh=force_refresh, range_str="5y")
    if not raw or not raw.get("records"):
        return JSONResponse(
            status_code=404,
            content={"success": False, "error_code": "STOCK_DATA_NOT_FOUND", "message": f"無法取得 {clean_ticker} 歷史序列"},
        )

    code = clean_ticker.replace(".TW", "").replace(".TWO", "")
    meta_info = STOCK_META.get(code, {"type": "etf" if code.startswith("00") else "stock"})
    fs = {
        **DEFAULT_FEE_SCHEDULE,
        "slippage_bps": slippage_bps,
        "min_commission_twd": min_commission_twd,
    }

    wf_report = run_v8_walkforward_backtest(
        ticker_code=clean_ticker,
        records=raw["records"],
        asset_type=meta_info.get("type"),
        warmup_days=warmup_days,
        test_days=test_days,
        step_days=step_days,
        atr_stop_mult=atr_stop_mult,
        fee_schedule=fs,
    )

    perturbation = None
    if include_perturbation and wf_report.get("status") == "OK":
        perturbation = run_perturbation_check(
            ticker_code=clean_ticker,
            records=raw["records"],
            asset_type=meta_info.get("type"),
            warmup_days=warmup_days,
            test_days=test_days,
            step_days=step_days,
            fee_schedule=fs,
        )

    return {
        "success": True,
        "api_version": "8.0.0",
        "walkforward": wf_report,
        "perturbation_check": perturbation,
    }


@app.post("/api/v1/v8/risk-audit")
def post_v8_risk_audit_api(body: V8RiskAuditRequestBody):
    try:
        clean_ticker = validate_ticker_symbol(body.ticker)
    except ValueError as e:
        raise AllocationValidationError("INVALID_TICKER", str(e), status_code=400)

    code = clean_ticker.replace(".TW", "").replace(".TWO", "")
    meta_info = STOCK_META.get(code, {"type": "etf" if code.startswith("00") else "stock"})

    entry_price = body.entry_price
    stop_loss_price = body.stop_loss_price
    atr14 = body.atr14

    if entry_price is None or (stop_loss_price is None and atr14 is None):
        raw = fetch_via_yahoo_api(clean_ticker, use_cache=True, range_str="5y")
        if not raw or not raw.get("records"):
            raise AllocationValidationError("STOCK_DATA_NOT_FOUND", f"無法取得 {clean_ticker} 行情資料", status_code=404)
        strat = evaluate_adaptive_strategy_timeline(
            records=raw["records"],
            ticker_code=code,
            asset_type=meta_info.get("type"),
            atr_stop_mult=body.atr_stop_mult,
        )
        if entry_price is None:
            entry_price = float(strat["latest_price"])
        if atr14 is None:
            atr14 = strat["indicators"].get("atr14")
        if stop_loss_price is None:
            stop_loss_price = strat["exit_framework"].get("initial_hard_stop")

    prices_map: Dict[str, float] = {}
    if body.custom_prices:
        prices_map = {k.replace(".TW", "").strip(): float(v) for k, v in body.custom_prices.items()}
    prices_map[code] = float(entry_price)

    if body.holdings:
        for h_code in body.holdings:
            c_clean = h_code.replace(".TW", "").strip()
            if c_clean not in prices_map:
                h_raw = fetch_via_yahoo_api(f"{c_clean}.TW", use_cache=True, range_str="6mo")
                if h_raw and h_raw.get("records"):
                    prices_map[c_clean] = float(h_raw["records"][-1]["Close"])

    audit = evaluate_three_layer_risk_audit(
        ticker_code=code,
        entry_price=float(entry_price),
        stop_loss_price=stop_loss_price,
        atr14=atr14,
        atr_stop_mult=body.atr_stop_mult,
        asset_type=meta_info.get("type"),
        confirmed_cash_twd=body.confirmed_cash_twd,
        cash_as_of_date=body.cash_as_of_date,
        unsettled_commitments_twd=body.unsettled_commitments_twd,
        other_reserves_twd=body.other_reserves_twd,
        emergency_fund_floor_twd=body.emergency_fund_floor_twd,
        monthly_essential_expense_twd=body.monthly_essential_expense_twd,
        total_investment_budget_cap_twd=body.total_investment_budget_cap_twd,
        requested_budget_twd=body.requested_budget_twd,
        tranche_id=body.tranche_id,
        portfolio_equity_twd=body.portfolio_equity_twd,
        risk_per_trade_pct=body.risk_per_trade_pct,
        current_drawdown_pct=body.current_drawdown_pct,
        portfolio_peak_equity_twd=body.portfolio_peak_equity_twd,
        holdings=body.holdings,
        all_prices_map=prices_map,
        concentration_policy=body.concentration_policy,
        tsmc_warning_threshold_pct=body.tsmc_warning_threshold_pct,
        fee_schedule=body.fee_schedule,
    )

    return {
        "success": True,
        "api_version": "8.0.0",
        "risk_audit": audit,
    }


frontend_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "../../frontend"))
if os.path.exists(frontend_dir):
    app.mount("/static", StaticFiles(directory=frontend_dir), name="static")


@app.get("/")
def read_root():
    index_path = os.path.join(frontend_dir, "index.html")
    if os.path.exists(index_path):
        return FileResponse(index_path)
    return {"message": "AI 投資研究與家庭風險保護輔助系統 API (V6.0) 運作中。"}
