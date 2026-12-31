"""
morning_briefing.py — 週一至週五 08:30 台股持股盤前買賣／觀望與預估參考價產出腳本
用途：供 GitHub Actions 雲端排程、本機排程或手動執行，動態讀取環境變數 HOLDINGS_JSON（存於 GitHub Secrets，不進公開程式碼），
結合 V7.0 葛蘭碧八大法則、V8.0 市場體制自適應引擎與台美韓日隔夜風向，產出客觀可追溯之盤前早報並推播至手機 LINE。
（純決策參考，絕不自動下單，亦不保證獲利；絕不在程式碼中硬編碼任何金鑰或私人庫存。）
"""

from __future__ import annotations
import argparse
import json
import os
import sys
from datetime import date, datetime
from zoneinfo import ZoneInfo
from briefing_delivery import run_delivery, window, local_now
from contextlib import redirect_stdout, redirect_stderr
from io import StringIO

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
BACKEND_DIR = os.path.join(ROOT_DIR, "backend")
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from app.services.data_fetcher import fetch_via_yahoo_api, fetch_twse_institutional_details, STOCK_NAMES
from app.core.granville_engine import evaluate_granville_signals_timeline
from app.core.adaptive_strategy_engine import evaluate_adaptive_strategy_timeline
from app.core.global_market_monitor import build_cross_market_dashboard
from app.core.indicators import round_twd

TZ_TAIPEI = ZoneInfo("Asia/Taipei")

# 未設定 HOLDINGS_JSON 時的公開觀察基準（0 股，不含任何私人庫存）
PUBLIC_FALLBACK_WATCHLIST = [
    {"code": "0050", "name": "元大台灣50", "shares": 0, "avg_cost": 0.0, "is_etf": True},
    {"code": "2330", "name": "台積電", "shares": 0, "avg_cost": 0.0, "is_etf": False},
]


def load_holdings_from_env() -> tuple[list[dict], bool]:
    """
    從環境變數 HOLDINGS_JSON 動態載入任意數量的台股／ETF 持股清單。
    格式範例：[{"code":"2330","name":"台積電","shares":200,"avg_cost":2171.65}, ...]
    """
    raw_json = (os.environ.get("HOLDINGS_JSON") or "").strip()
    if not raw_json:
        return list(PUBLIC_FALLBACK_WATCHLIST), False

    parsed = json.loads(raw_json)
    if not isinstance(parsed, list) or len(parsed) == 0:
        return list(PUBLIC_FALLBACK_WATCHLIST), False

    normalized: list[dict] = []
    for entry in parsed:
        if not isinstance(entry, dict) or not entry.get("code"):
            continue
        code = str(entry["code"]).replace(".TW", "").replace(".TWO", "").strip().upper()
        name = str(entry.get("name") or STOCK_NAMES.get(code, code)).strip()
        shares = max(0, int(entry.get("shares") or 0))
        avg_cost = max(0.0, float(entry.get("avg_cost") or 0.0))
        is_etf = bool(entry["is_etf"]) if "is_etf" in entry else code.startswith("00")
        suffix = str(entry.get("suffix") or ".TW").strip()
        normalized.append({
            "code": code,
            "name": name,
            "shares": shares,
            "avg_cost": avg_cost,
            "is_etf": is_etf,
            "suffix": suffix,
        })

    if not normalized:
        return list(PUBLIC_FALLBACK_WATCHLIST), False
    return normalized, True


def _compute_reference_prices(
    close: float,
    atr14: float,
    ma20: float | None,
    ma60: float | None,
    stop_price: float | None,
    regime: str,
    v8_sig: str,
    gran_confirmed: list[str],
    is_etf: bool,
):
    """依客觀技術位階 (Close / MA20 / MA60 / ATR14 / 初始停損) 計算預估掛單參考價區間，絕不憑空捏造目標價。"""
    atr = atr14 if (atr14 and atr14 > 0) else close * 0.025
    buy_high = round_twd(close - 0.35 * atr, 2)
    buy_low = round_twd(close - 1.0 * atr, 2)
    trim_ref = round_twd(close + 1.5 * atr, 2)
    stop_ref = round_twd(stop_price, 2) if stop_price else round_twd(close - 2.0 * atr, 2)

    has_buy_gran = any(r in ("B1", "B2", "B3") for r in gran_confirmed)
    has_sell_gran = any(r in ("S1", "S2", "S3") for r in gran_confirmed)
    has_s4 = "S4" in gran_confirmed

    if regime in ("HIGH_VOL_CRISIS", "BEAR_TREND"):
        action = "🟡 觀望暫緩買進（ETF 核心續抱）" if is_etf else "🟡 觀望暫緩加碼（濾網防接刀）"
        buy_note = f"暫不追價；深度支撐觀察 ${buy_low}~${buy_high}"
        sell_note = (
            f"長線 ETF 不全清；反彈參考壓力 ${trim_ref}"
            if is_etf
            else f"防守停損 ${stop_ref}；反彈調節 ${trim_ref}"
        )
    elif v8_sig == "BUY" or has_buy_gran:
        action = "🟢 可評估分批買進（須先過 45 萬底線）"
        buy_note = f"參考分批掛單區 ${buy_low}~${close:.2f}"
        sell_note = f"防守停損 ${stop_ref}；獲利追蹤啟動 ${trim_ref}"
    elif has_sell_gran:
        action = "🟡 暫停加碼（長線 ETF 續抱）" if is_etf else "🔴 注意轉弱（評估減碼或守停損）"
        buy_note = f"暫不買進；回穩觀察 ${buy_low}"
        sell_note = (
            f"核心 ETF 續抱；短線壓力 ${trim_ref}"
            if is_etf
            else f"跌破防守 ${stop_ref} 停損；反彈減碼 ${close:.2f}~${trim_ref}"
        )
    elif has_s4:
        action = "🟡 高檔過熱勿追高（可評估小幅獲利）"
        buy_note = f"勿追高；等拉回支撐 ${buy_low}~${buy_high}"
        sell_note = f"高檔分批獲利參考 ${close:.2f}~${trim_ref}"
    else:
        action = "🟡 觀望等待（維持原定紀律）"
        buy_note = f"拉回觀察區 ${buy_low}~${buy_high}"
        sell_note = f"防守參考 ${stop_ref}；高檔參考 ${trim_ref}"

    return action, buy_note, sell_note, stop_ref, trim_ref


def build_briefing_payload(*, strict: bool = False) -> tuple[str, str]:
    """同時產出 (Markdown 完整報表, LINE 手機易讀精簡訊息)。"""
    now_tw = datetime.now(TZ_TAIPEI)
    date_str = now_tw.strftime("%Y-%m-%d")
    time_str = now_tw.strftime("%H:%M")

    holdings_list, is_from_secret = load_holdings_from_env()
    count_n = len(holdings_list)
    if strict and not is_from_secret:
        raise ValueError("HOLDINGS_JSON 未設定或無有效持股")

    gm = build_cross_market_dashboard(
        fetch_yahoo_fn=fetch_via_yahoo_api,
        fetch_twse_inst_fn=fetch_twse_institutional_details,
        force_refresh=True,
    )
    sync_warn = gm.get("synchronization_check", {}).get("warning_zh", "")
    risk_notes = "；".join(gm.get("cross_market_risk_notes_zh", []))

    rows_md = []
    line_blocks = []
    total_cost = 0.0
    total_mkt = 0.0

    for item in holdings_list:
        code = item["code"]
        suffix = item.get("suffix", ".TW")
        tk = f"{code}{suffix}"
        raw = fetch_via_yahoo_api(tk, use_cache=False, force_refresh=True, range_str="5y")
        if (not raw or not raw.get("records")) and suffix == ".TW":
            # 自動嘗試上櫃 (.TWO) 代碼
            tk = f"{code}.TWO"
            raw = fetch_via_yahoo_api(tk, use_cache=False, force_refresh=True, range_str="5y")

        if not raw or not raw.get("records"):
            if strict:
                raise ValueError("至少一個標的缺少收盤資料，待下一次補送")
            rows_md.append(f"| `{code}` {item['name']} | 資料暫缺 | -- | ⚠️ 暫無報價 | -- | -- |")
            line_blocks.append(f"• {code} {item['name']}：⚠️ 暫無報價")
            continue

        recs = raw["records"]
        if strict:
            # 盤前只採用早於當地今日的完成交易日資料。
            recs = [r for r in recs if str(r.get("Date", ""))[:10] < date_str and r.get("Date")]
            if not recs:
                raise ValueError("缺少已完成交易日資料")
        last_close = float(recs[-1]["Close"])
        as_of = recs[-1]["Date"]

        shares = item["shares"]
        avg_cost = item["avg_cost"]
        cost = shares * avg_cost
        mkt = shares * last_close
        pnl_pct = ((mkt - cost) / cost * 100.0) if (shares > 0 and cost > 0) else None
        if shares > 0:
            total_mkt += mkt
            if cost > 0:
                total_cost += cost

        st = evaluate_adaptive_strategy_timeline(records=recs, ticker_code=tk)
        gran = evaluate_granville_signals_timeline(records=recs, ma_window=200)
        gran_confirmed = [s["rule_id"] for s in gran.get("active_confirmed_signals", [])]

        regime = st["regime"]["current"]
        v8_sig = st["entry_signal"]["signal"]
        atr14 = st["indicators"].get("atr14") or (last_close * 0.025)
        ma20 = st["indicators"].get("ma20")
        ma60 = st["indicators"].get("ma60")
        stop_p = st["exit_framework"].get("initial_hard_stop")

        action, buy_note, sell_note, stop_ref, trim_ref = _compute_reference_prices(
            close=last_close,
            atr14=atr14,
            ma20=ma20,
            ma60=ma60,
            stop_price=stop_p,
            regime=regime,
            v8_sig=v8_sig,
            gran_confirmed=gran_confirmed,
            is_etf=item["is_etf"],
        )

        gran_tag = ", ".join(gran_confirmed) if gran_confirmed else "無"
        cost_str = f"均價 ${avg_cost:.2f} ({pnl_pct:+.1f}%)" if pnl_pct is not None else "觀察中（未填均價）"
        rows_md.append(
            f"| `{code}` {item['name']} | ${last_close:.2f} ({as_of})<br>{cost_str} "
            f"| `{regime}`<br>八法則: {gran_tag} "
            f"| **{action}** | {buy_note} | {sell_note} |"
        )
        line_cost_tag = f" (均 ${avg_cost:.2f}, {pnl_pct:+.1f}%)" if pnl_pct is not None else ""
        line_blocks.append(
            f"【{code} {item['name']}】收 ${last_close:.2f}{line_cost_tag}\n"
            f"▸ 建議：{action}\n"
            f"▸ 買進參考：{buy_note}\n"
            f"▸ 賣出/防守：{sell_note}"
        )

    total_pnl = total_mkt - total_cost
    total_pnl_pct = ((total_pnl / total_cost) * 100.0) if total_cost > 0 else 0.0
    cb_status = (
        "🛑 觸發 15% 熔斷（禁止加碼）"
        if total_pnl_pct <= -15
        else ("⚠️ 達 8% 警戒線（額度減半）" if total_pnl_pct <= -8 else "✅ 正常範圍 (<8%)")
    )

    source_note = "GitHub Secret / 環境變數 HOLDINGS_JSON" if is_from_secret else "公開預設觀察基準"
    val_line = (
        f"💼 估值 ${total_mkt:,.0f}｜損益 {total_pnl:+,.0f} ({total_pnl_pct:+.2f}%)"
        if total_cost > 0
        else f"💼 追蹤標的數：{count_n} 檔（未設定成本均價）"
    )

    md = f"""# 📈 台股持股盤前買賣／觀望早報（{date_str} {time_str} 台北時間・共 {count_n} 檔）

> **免責與風控提醒**：本早報依最新已完成交易日收盤資料、V8.0 市場體制引擎與葛蘭碧八大法則客觀計算（清單來源：{source_note}），**僅供盤前掛單參考，非保證獲利之買賣指令，嚴禁自動下單**。任何買進前請務必確認家庭緊急預備金維持在 **NT$450,000** 以上。

## 1. 持股即時概況與組合回撤檢核
- {val_line}
- **V8.0 組合回撤護欄**：{cb_status}

## 2. 標的盤前建議與預估參考價位表

| 標的 | 最新收盤 / 持股均價 | V8 體制 / 八法則 | 盤前建議動作 | 預估參考買進價區間 | 防守停損 / 參考調節價 |
|---|---|---|---|---|---|
{chr(10).join(rows_md)}

## 3. 台、美、韓、日隔夜市場風向
- **跨市場同步檢核**：{sync_warn}
- **風險提示**：{risk_notes}
"""

    line_text = (
        f"📈 台股盤前早報 ({date_str} {time_str}・{count_n}檔)\n"
        f"{val_line}\n"
        f"🛡️ 回撤護欄：{cb_status}\n"
        f"────────────────\n"
        + "\n\n".join(line_blocks)
        + "\n────────────────\n"
        f"🌏 隔夜風向：{risk_notes}\n"
        f"📌 提醒：僅供盤前參考，不自動下單；買進前請確認留足 45 萬緊急預備金。\n"
        f"🌐 完整圖表：https://2026investment-analysis.vercel.app/"
    )
    if len(line_text) > 4900:
        line_text = line_text[:4880] + "\n...(內容過長已截斷)"

    return md, line_text


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    parser = argparse.ArgumentParser(description="台股持股盤前早報產生器")
    parser.add_argument("--push-line", action="store_true", help="在台北時間投遞時段安全推播 LINE（同日冪等）")
    parser.add_argument("--check", action="store_true", help="唯讀檢查排程時段，不讀持股、不呼叫 LINE")
    parser.add_argument("--expected-date", type=date.fromisoformat, help="預期台北日期，跨日的排程不發送")
    args = parser.parse_args()

    if args.check:
        print(f"[BRIEFING_CHECK] {window(local_now())}; 未呼叫市場資料或 LINE")
        return 0

    if not args.push_line:
        # 僅限本機閱讀；公開 GitHub Actions 不使用這個模式。
        md_report, _ = build_briefing_payload()
        print(md_report)
        return 0

    def private_message() -> str:
        # 第三方/上游函式可能印出私人標的或例外內容。在公開流程只輸出狀態碼。
        with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            _, text = build_briefing_payload(strict=True)
        return text

    ok, status = run_delivery(
        token=(os.environ.get("LINE_CHANNEL_ACCESS_TOKEN") or "").strip(),
        user_id=(os.environ.get("LINE_USER_ID") or "").strip(),
        build_message=private_message,
        expected_day=args.expected_date,
    )
    print(f"[LINE_PUSH] {status}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
