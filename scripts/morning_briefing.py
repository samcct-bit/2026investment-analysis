"""
morning_briefing.py — 週一至週五 08:30 台股六檔持股盤前買賣／觀望與預估參考價產出腳本
用途：供排程自動化、GitHub Actions 雲端排程或手動執行，結合 V7.0 葛蘭碧八大法則、V8.0 市場體制自適應引擎與台美韓日隔夜風向，
產出客觀、可追溯的盤前決策輔助早報，並可透過環境變數 LINE_CHANNEL_ACCESS_TOKEN 與 LINE_USER_ID 推播至手機 LINE。
（純決策參考，絕不自動下單，亦不保證獲利；絕不在程式碼中硬編碼任何金鑰。）
"""

from __future__ import annotations
import argparse
import os
import sys
from datetime import datetime
from zoneinfo import ZoneInfo
import requests

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
BACKEND_DIR = os.path.join(ROOT_DIR, "backend")
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from app.services.data_fetcher import fetch_via_yahoo_api, fetch_twse_institutional_details
from app.core.granville_engine import evaluate_granville_signals_timeline
from app.core.adaptive_strategy_engine import evaluate_adaptive_strategy_timeline
from app.core.global_market_monitor import build_cross_market_dashboard
from app.core.indicators import round_twd

TZ_TAIPEI = ZoneInfo("Asia/Taipei")

SIX_HOLDINGS = [
    {"code": "0050",   "name": "元大台灣50",   "shares": 2000,  "avg_cost": 93.73,   "is_etf": True},
    {"code": "006208", "name": "富邦台50",     "shares": 250,   "avg_cost": 211.34,  "is_etf": True},
    {"code": "009816", "name": "凱基台灣TOP50", "shares": 16000, "avg_cost": 14.12,   "is_etf": True},
    {"code": "2308",   "name": "台達電",       "shares": 30,    "avg_cost": 1123.33, "is_etf": False},
    {"code": "2330",   "name": "台積電",       "shares": 200,   "avg_cost": 2171.65, "is_etf": False},
    {"code": "2454",   "name": "聯發科",       "shares": 15,    "avg_cost": 3780.00, "is_etf": False},
]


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


def build_briefing_payload() -> tuple[str, str]:
    """同時產出 (Markdown 完整報表, LINE 手機易讀精簡訊息)。"""
    now_tw = datetime.now(TZ_TAIPEI)
    date_str = now_tw.strftime("%Y-%m-%d")
    time_str = now_tw.strftime("%H:%M")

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

    for item in SIX_HOLDINGS:
        code = item["code"]
        tk = f"{code}.TW"
        raw = fetch_via_yahoo_api(tk, use_cache=False, force_refresh=True, range_str="5y")
        if not raw or not raw.get("records"):
            rows_md.append(f"| `{code}` {item['name']} | 資料暫缺 | -- | ⚠️ 暫無報價 | -- | -- |")
            line_blocks.append(f"• {code} {item['name']}：⚠️ 暫無報價")
            continue

        recs = raw["records"]
        last_close = float(recs[-1]["Close"])
        as_of = recs[-1]["Date"]

        cost = item["shares"] * item["avg_cost"]
        mkt = item["shares"] * last_close
        pnl_pct = ((mkt - cost) / cost * 100.0) if cost > 0 else 0.0
        total_cost += cost
        total_mkt += mkt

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
        rows_md.append(
            f"| `{code}` {item['name']} | ${last_close:.2f} ({as_of})<br>均價 ${item['avg_cost']:.2f} ({pnl_pct:+.1f}%) "
            f"| `{regime}`<br>八法則: {gran_tag} "
            f"| **{action}** | {buy_note} | {sell_note} |"
        )
        line_blocks.append(
            f"【{code} {item['name']}】收 ${last_close:.2f} (均 ${item['avg_cost']:.2f}, {pnl_pct:+.1f}%)\n"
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

    md = f"""# 📈 台股六檔持股盤前買賣／觀望早報（{date_str} {time_str} 台北時間）

> **免責與風控提醒**：本早報依最新已完成交易日收盤資料、V8.0 市場體制引擎與葛蘭碧八大法則客觀計算，**僅供盤前掛單參考，非保證獲利之買賣指令，嚴禁自動下單**。任何買進前請務必確認家庭緊急預備金維持在 **NT$450,000** 以上。

## 1. 六檔持股即時概況與組合回撤檢核
- **總投入成本**：NT${total_cost:,.0f}｜**最新估值**：NT${total_mkt:,.0f}｜**帳面損益**：**{total_pnl:+,.0f} 元 ({total_pnl_pct:+.2f}%)**
- **V8.0 組合回撤護欄**：{cb_status}

## 2. 六檔標的盤前建議與預估參考價位表

| 標的 | 最新收盤 / 持股均價 | V8 體制 / 八法則 | 盤前建議動作 | 預估參考買進價區間 | 防守停損 / 參考調節價 |
|---|---|---|---|---|---|
{chr(10).join(rows_md)}

## 3. 台、美、韓、日隔夜市場風向
- **跨市場同步檢核**：{sync_warn}
- **風險提示**：{risk_notes}
"""

    line_text = (
        f"📈 台股六檔盤前早報 ({date_str} {time_str})\n"
        f"💼 估值 ${total_mkt:,.0f}｜損益 {total_pnl:+,.0f} ({total_pnl_pct:+.2f}%)\n"
        f"🛡️ 回撤護欄：{cb_status}\n"
        f"────────────────\n"
        + "\n\n".join(line_blocks)
        + "\n────────────────\n"
        f"🌏 隔夜風向：{risk_notes}\n"
        f"📌 提醒：僅供盤前參考，不自動下單；買進前請確認留足 45 萬緊急預備金。\n"
        f"🌐 完整圖表：https://2026investment-analysis.vercel.app/"
    )
    # LINE single text message max length is 5000 chars
    if len(line_text) > 4900:
        line_text = line_text[:4880] + "\n...(內容過長已截斷)"

    return md, line_text


def send_line_push_message(text: str) -> tuple[bool, str]:
    """透過官方 LINE Messaging API 推播文字訊息至指定 User ID。"""
    token = (os.environ.get("LINE_CHANNEL_ACCESS_TOKEN") or "").strip()
    user_id = (os.environ.get("LINE_USER_ID") or "").strip()
    if not token or not user_id:
        return False, "未設定環境變數 LINE_CHANNEL_ACCESS_TOKEN 或 LINE_USER_ID，略過 LINE 推播。"

    url = "https://api.line.me/v2/bot/message/push"
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {token}",
    }
    payload = {
        "to": user_id,
        "messages": [{"type": "text", "text": text}],
    }
    try:
        resp = requests.post(url, headers=headers, json=payload, timeout=15)
        if resp.status_code == 200:
            return True, "LINE Messaging API 推播成功 (HTTP 200)"
        return False, f"LINE 推播失敗 (HTTP {resp.status_code}): {resp.text[:200]}"
    except Exception as exc:
        return False, f"LINE 推播連線異常: {exc}"


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    parser = argparse.ArgumentParser(description="台股六檔持股盤前早報產生器")
    parser.add_argument("--push-line", action="store_true", help="產出早報後透過 LINE Messaging API 推播至手機")
    args = parser.parse_args()

    md_report, line_msg = build_briefing_payload()
    print(md_report)

    if args.push_line:
        ok, status_msg = send_line_push_message(line_msg)
        print(f"\n[LINE_PUSH] {status_msg}")
        if not ok:
            sys.exit(1)
