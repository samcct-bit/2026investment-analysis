"""
global_market_monitor.py — 台灣、美國、韓國、日本四國股匯市交叉風險監控模組
整合清單：
1. 台灣 (TW)：加權指數 (^TWII)、櫃買指數 (^TWOII)、外資及三大法人買賣超 (TWSE BFI82U)、USD/TWD (USDTWD=X)。
2. 美國 (US)：S&P 500 (^GSPC)、Nasdaq (^IXIC)、費城半導體 SOX (^SOX)、VIX (^VIX)、美國 10 年期公債殖利率 (^TNX)、美元指數 DXY (DX-Y.NYB)、台積電 ADR (TSM)。
3. 韓國 (KR)：KOSPI (^KS11)、USD/KRW (KRW=X)、三星電子 (005930.KS)、SK海力士 (000660.KS)。
4. 日本 (JP)：Nikkei 225 (^N225)、TOPIX 東證指數指標 (1306.T NEXT FUNDS TOPIX ETF / ^TOPX)、USD/JPY (JPY=X)。

嚴格遵循規範：
- 絕不以不明爬蟲、未授權 API 或虛構數據填充欄位（若某指標上游暫時無法連線，誠實標示 UNAVAILABLE）。
- 每個指標均顯示：資料來源 (provider)、最後市場資料時間 (market_time / as_of)、系統取得時間 (fetched_at)、資料更新頻率 (update_frequency)、延遲或失效狀態 (market_status / status_label_zh)。
- 明確檢查美股與亞洲市場之交易日、時區與假日差異：當跨市場資料尚未更新至可比對的交易時段時，醒目提示「⚠️ 資料時間不一致（跨時區非同步行情）」。
"""

from __future__ import annotations
import time
import concurrent.futures
from datetime import datetime
from typing import Any, Dict, List, Optional

from .indicators import round_twd
from .market_time import (
    TZ_TAIPEI,
    TZ_NEW_YORK,
    TZ_TOKYO,
    TZ_SEOUL,
    classify_market_status,
    get_us_dst_info,
)

GLOBAL_MARKET_SPECS: List[Dict[str, str]] = [
    # 台灣市場 (TW)
    {
        "id": "tw_taiex",
        "region": "TW",
        "region_zh": "台灣市場",
        "symbol": "^TWII",
        "name_zh": "臺灣加權股價指數 (TAIEX)",
        "timezone": "Asia/Taipei",
        "unit": "點",
        "update_frequency": "台股交易日 09:00–13:30 (收盤日終與延遲快照)",
        "source_name": "Yahoo Finance Chart API v8 (對照臺灣證券交易所)",
        "official_url": "https://www.twse.com.tw/",
    },
    {
        "id": "tw_tpex",
        "region": "TW",
        "region_zh": "台灣市場",
        "symbol": "^TWOII",
        "name_zh": "櫃買中心指數 (TPEx OTC)",
        "timezone": "Asia/Taipei",
        "unit": "點",
        "update_frequency": "台股交易日 09:00–13:30 (中小型股風向)",
        "source_name": "Yahoo Finance Chart API v8 (對照證券櫃檯買賣中心)",
        "official_url": "https://www.tpex.org.tw/",
    },
    {
        "id": "tw_usdtwd",
        "region": "TW",
        "region_zh": "台灣市場",
        "symbol": "USDTWD=X",
        "name_zh": "USD/TWD 美元兌新台幣匯率",
        "timezone": "Asia/Taipei",
        "unit": "TWD / 1 USD (上升=台幣貶值)",
        "update_frequency": "外匯市場交易時段指示性報價",
        "source_name": "Yahoo Finance Interbank FX (非央行官方結算價)",
        "official_url": "https://www.cbc.gov.tw/",
    },
    # 美國市場 (US)
    {
        "id": "us_sp500",
        "region": "US",
        "region_zh": "美國市場",
        "symbol": "^GSPC",
        "name_zh": "S&P 500 標普500指數",
        "timezone": "America/New_York",
        "unit": "點",
        "update_frequency": "美股交易日 09:30–16:00 ET",
        "source_name": "Yahoo Finance Chart API v8 (S&P Dow Jones Indices)",
        "official_url": "https://finance.yahoo.com/quote/%5EGSPC",
    },
    {
        "id": "us_nasdaq",
        "region": "US",
        "region_zh": "美國市場",
        "symbol": "^IXIC",
        "name_zh": "Nasdaq 那斯達克綜合指數",
        "timezone": "America/New_York",
        "unit": "點",
        "update_frequency": "美股交易日 09:30–16:00 ET",
        "source_name": "Yahoo Finance Chart API v8 (NASDAQ)",
        "official_url": "https://finance.yahoo.com/quote/%5EIXIC",
    },
    {
        "id": "us_sox",
        "region": "US",
        "region_zh": "美國市場",
        "symbol": "^SOX",
        "name_zh": "費城半導體指數 (PHLX Semiconductor)",
        "timezone": "America/New_York",
        "unit": "點",
        "update_frequency": "美股交易日 09:30–16:00 ET",
        "source_name": "Yahoo Finance Chart API v8 (PHLX)",
        "official_url": "https://finance.yahoo.com/quote/%5ESOX",
    },
    {
        "id": "us_vix",
        "region": "US",
        "region_zh": "美國市場",
        "symbol": "^VIX",
        "name_zh": "CBOE VIX 波動率恐慌指數",
        "timezone": "America/New_York",
        "unit": "點 (>25 代表避險情緒升溫)",
        "update_frequency": "美股交易日盤中與日終",
        "source_name": "Yahoo Finance Chart API v8 (CBOE)",
        "official_url": "https://finance.yahoo.com/quote/%5EVIX",
    },
    {
        "id": "us_tnx",
        "region": "US",
        "region_zh": "美國市場",
        "symbol": "^TNX",
        "name_zh": "美國 10 年期公債殖利率 (10Y Yield)",
        "timezone": "America/New_York",
        "unit": "% (殖利率基準)",
        "update_frequency": "美債交易時段",
        "source_name": "Yahoo Finance Chart API v8 (CBOE 10-Yr Treasury Note Yield Index)",
        "official_url": "https://finance.yahoo.com/quote/%5ETNX",
    },
    {
        "id": "us_dxy",
        "region": "US",
        "region_zh": "美國市場",
        "symbol": "DX-Y.NYB",
        "name_zh": "美元指數 (US Dollar Index DXY)",
        "timezone": "America/New_York",
        "unit": "點",
        "update_frequency": "國際匯市交易時段",
        "source_name": "Yahoo Finance Chart API v8 (ICE US Dollar Index)",
        "official_url": "https://finance.yahoo.com/quote/DX-Y.NYB",
    },
    # 韓國市場 (KR)
    {
        "id": "kr_kospi",
        "region": "KR",
        "region_zh": "韓國市場",
        "symbol": "^KS11",
        "name_zh": "韓國綜合股價指數 (KOSPI)",
        "timezone": "Asia/Seoul",
        "unit": "點",
        "update_frequency": "韓股交易日 09:00–15:30 KST",
        "source_name": "Yahoo Finance Chart API v8 (KRX 韓國交易所)",
        "official_url": "http://global.krx.co.kr/",
    },
    {
        "id": "kr_usdkrw",
        "region": "KR",
        "region_zh": "韓國市場",
        "symbol": "KRW=X",
        "name_zh": "USD/KRW 美元兌韓元匯率",
        "timezone": "Asia/Seoul",
        "unit": "KRW / 1 USD (上升=韓元貶值)",
        "update_frequency": "國際外匯即期指示性報價",
        "source_name": "Yahoo Finance Interbank FX",
        "official_url": "https://finance.yahoo.com/quote/KRW=X",
    },
    {
        "id": "kr_samsung",
        "region": "KR",
        "region_zh": "韓國市場",
        "symbol": "005930.KS",
        "name_zh": "三星電子 (Samsung Electronics)",
        "timezone": "Asia/Seoul",
        "unit": "韓元 (KRW)",
        "update_frequency": "韓股交易日 09:00–15:30 KST (韓國半導體代表)",
        "source_name": "Yahoo Finance Chart API v8 (KRX: 005930)",
        "official_url": "https://finance.yahoo.com/quote/005930.KS",
    },
    {
        "id": "kr_skhynix",
        "region": "KR",
        "region_zh": "韓國市場",
        "symbol": "000660.KS",
        "name_zh": "SK 海力士 (SK Hynix - AI HBM 記憶體指標)",
        "timezone": "Asia/Seoul",
        "unit": "韓元 (KRW)",
        "update_frequency": "韓股交易日 09:00–15:30 KST (韓國半導體代表)",
        "source_name": "Yahoo Finance Chart API v8 (KRX: 000660)",
        "official_url": "https://finance.yahoo.com/quote/000660.KS",
    },
    # 日本市場 (JP)
    {
        "id": "jp_nikkei225",
        "region": "JP",
        "region_zh": "日本市場",
        "symbol": "^N225",
        "name_zh": "日經 225 指數 (Nikkei 225)",
        "timezone": "Asia/Tokyo",
        "unit": "點",
        "update_frequency": "日股交易日 09:00–15:00 JST",
        "source_name": "Yahoo Finance Chart API v8 (TSE 東京證交所)",
        "official_url": "https://indexes.nikkei.co.jp/nkave",
    },
    {
        "id": "jp_topix",
        "region": "JP",
        "region_zh": "日本市場",
        "symbol": "1306.T",
        "name_zh": "TOPIX 東證股價指數 (以 1306.T 東證指數連動型 ETF 為公開即時對照基準)",
        "timezone": "Asia/Tokyo",
        "unit": "日圓 (JPY)",
        "update_frequency": "日股交易日 09:00–15:00 JST",
        "source_name": "Yahoo Finance Chart API v8 (TSE: 1306 NEXT FUNDS TOPIX ETF；因 Yahoo 對 ^TOPX 停止免費日K供給，誠實採用日本最大東證ETF基準)",
        "official_url": "https://finance.yahoo.com/quote/1306.T",
    },
    {
        "id": "jp_usdjpy",
        "region": "JP",
        "region_zh": "日本市場",
        "symbol": "JPY=X",
        "name_zh": "USD/JPY 美元兌日圓匯率",
        "timezone": "Asia/Tokyo",
        "unit": "JPY / 1 USD (上升=日圓貶值)",
        "update_frequency": "國際外匯即期指示性報價",
        "source_name": "Yahoo Finance Interbank FX",
        "official_url": "https://finance.yahoo.com/quote/JPY=X",
    },
]


def build_cross_market_dashboard(
    *,
    fetch_yahoo_fn,
    fetch_twse_inst_fn,
    force_refresh: bool = False,
) -> Dict[str, Any]:
    """
    並行抓取台灣、美國、韓國、日本四國股匯市指標，並執行跨時區交易日同步性檢核与交叉風險判斷。
    """
    now_ts = time.time()
    fetched_iso = datetime.fromtimestamp(now_ts, tz=TZ_TAIPEI).isoformat()

    tz_lookup = {
        "Asia/Taipei": TZ_TAIPEI,
        "America/New_York": TZ_NEW_YORK,
        "Asia/Seoul": TZ_SEOUL,
        "Asia/Tokyo": TZ_TOKYO,
    }

    def _fetch_single_spec(spec: Dict[str, str]) -> Dict[str, Any]:
        sym = spec["symbol"]
        raw = fetch_yahoo_fn(sym, use_cache=not force_refresh, force_refresh=force_refresh, range_str="1mo")
        if (not raw or not raw.get("records")) and spec["id"] == "tw_tpex":
            try:
                import requests as _req
                r_tpex = _req.get("https://www.tpex.org.tw/openapi/v1/tpex_index", timeout=6)
                if r_tpex.status_code == 200:
                    tpex_rows = r_tpex.json()
                    if isinstance(tpex_rows, list) and len(tpex_rows) >= 2:
                        parsed_recs = []
                        for tr in tpex_rows[-10:]:
                            d_raw = str(tr.get("Date", "")).strip()
                            if len(d_raw) == 8 and d_raw.isdigit():
                                d_iso = f"{d_raw[:4]}-{d_raw[4:6]}-{d_raw[6:8]}"
                            else:
                                continue
                            c_val = float(str(tr.get("Close", "0")).replace(",", ""))
                            if c_val > 0:
                                parsed_recs.append({"Date": d_iso, "Close": c_val})
                        if parsed_recs:
                            raw = {
                                "records": parsed_recs,
                                "market_ts": None,
                                "fetched_at_ts": now_ts,
                                "cached_at_ts": now_ts,
                            }
                            spec = {
                                **spec,
                                "source_name": "證券櫃檯買賣中心 (TPEx OpenAPI v1 /tpex_index 官方端點)",
                            }
            except Exception:
                pass
        if not raw or not raw.get("records"):
            return {
                **spec,
                "status": "UNAVAILABLE",
                "status_label_zh": "⚠️ 上游暫無報價或休市未返回（不填充虛構數據）",
                "latest_value": None,
                "prev_close": None,
                "change": None,
                "pct_change": None,
                "as_of_date": None,
                "market_time_iso": None,
                "fetched_at_iso": fetched_iso,
                "is_stale": True,
            }

        recs = raw["records"]
        latest_r = recs[-1]
        prev_r = recs[-2] if len(recs) >= 2 else latest_r
        val = float(latest_r["Close"])
        prev_val = float(prev_r["Close"])
        chg = val - prev_val
        pct = (chg / prev_val * 100.0) if prev_val > 0 else 0.0

        mkt_ts = raw.get("market_ts")
        tz_obj = tz_lookup.get(spec["timezone"], TZ_TAIPEI)
        if mkt_ts and mkt_ts > 0:
            as_of_local = datetime.fromtimestamp(mkt_ts, tz=tz_obj).strftime("%Y-%m-%d")
            mkt_time_iso = datetime.fromtimestamp(mkt_ts, tz=tz_obj).isoformat()
        else:
            as_of_local = latest_r["Date"]
            mkt_time_iso = f"{as_of_local}T16:00:00"

        mkt_cat = "TWSE" if spec["region"] == "TW" and sym != "USDTWD=X" else (
            "US" if spec["region"] == "US" else spec["region"]
        )
        st_info = classify_market_status(mkt_cat, as_of_local, mkt_ts)

        return {
            **spec,
            "status": st_info["market_status"],
            "status_label_zh": st_info["status_label_zh"],
            "latest_value": round_twd(val, 2),
            "prev_close": round_twd(prev_val, 2),
            "change": round_twd(chg, 2),
            "pct_change": round_twd(pct, 2),
            "as_of_date": as_of_local,
            "market_time_iso": mkt_time_iso,
            "fetched_at_iso": datetime.fromtimestamp(raw["fetched_at_ts"], tz=TZ_TAIPEI).isoformat(),
            "is_carried_over": st_info["is_carried_over"],
            "is_stale": st_info["is_stale"],
            "delay_type": st_info["delay_type"],
        }

    items_by_id: Dict[str, Dict[str, Any]] = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as executor:
        fut_map = {executor.submit(_fetch_single_spec, sp): sp["id"] for sp in GLOBAL_MARKET_SPECS}
        fut_inst = executor.submit(fetch_twse_inst_fn)
        for fut in concurrent.futures.as_completed(fut_map):
            sid = fut_map[fut]
            items_by_id[sid] = fut.result()
        twse_inst = fut_inst.result()

    # 整理台灣外資買賣超專項指標 (從 TWSE BFI82U 拆出「外資及陸資(不含外資自營商)」與「三大法人合計」)
    foreign_net_twd: Optional[int] = None
    if twse_inst and twse_inst.get("breakdown"):
        for b_row in twse_inst["breakdown"]:
            if "外資及陸資" in b_row.get("category", ""):
                foreign_net_twd = b_row.get("net_diff_twd")
                break

    tw_foreign_indicator = {
        "id": "tw_foreign_flow",
        "region": "TW",
        "region_zh": "台灣市場",
        "symbol": "TWSE:BFI82U",
        "name_zh": "證交所外資及陸資買賣超 / 三大法人合計",
        "timezone": "Asia/Taipei",
        "unit": "新台幣億元",
        "update_frequency": "台股交易日盤後約 15:00–16:30 更新",
        "source_name": "臺灣證券交易所 BFI82U 官方端點",
        "official_url": "https://www.twse.com.tw/zh/trading/foreign/bfi82u.html",
        "status": "CLOSED" if twse_inst else "UNAVAILABLE",
        "status_label_zh": f"證交所盤後結算 ({twse_inst['as_of_date']})" if twse_inst else "⚠️ 盤中未結算或證交所端點連線逾時",
        "latest_value": round_twd(foreign_net_twd / 100_000_000.0, 2) if foreign_net_twd is not None else (
            twse_inst.get("total_net_buy_billion_twd") if twse_inst else None
        ),
        "total_three_institutions_billion_twd": twse_inst.get("total_net_buy_billion_twd") if twse_inst else None,
        "foreign_only_billion_twd": round_twd(foreign_net_twd / 100_000_000.0, 2) if foreign_net_twd is not None else None,
        "pct_change": None,
        "as_of_date": twse_inst.get("as_of_date") if twse_inst else None,
        "market_time_iso": f"{twse_inst['as_of_date']}T15:30:00+08:00" if twse_inst else None,
        "fetched_at_iso": fetched_iso,
        "is_stale": False if twse_inst else True,
    }

    # 按市場分組 (TW, US, KR, JP)
    grouped: Dict[str, List[Dict[str, Any]]] = {"TW": [], "US": [], "KR": [], "JP": []}
    for sp in GLOBAL_MARKET_SPECS:
        item = items_by_id[sp["id"]]
        grouped[sp["region"]].append(item)
        if sp["id"] == "tw_tpex":
            grouped["TW"].append(tw_foreign_indicator)

    # 跨市場交易日與時區一致性檢核 (Cross-Market Time Synchronization Check)
    tw_date = items_by_id["tw_taiex"].get("as_of_date")
    us_date = items_by_id["us_sox"].get("as_of_date")
    kr_date = items_by_id["kr_kospi"].get("as_of_date")
    jp_date = items_by_id["jp_nikkei225"].get("as_of_date")

    distinct_dates = {d for d in (tw_date, us_date, kr_date, jp_date) if d is not None}
    is_time_synchronized = len(distinct_dates) <= 1

    sync_warning_zh = (
        f"⚠️ 跨市場資料時間不一致提醒：目前台灣 ({tw_date or '--'})、美國 ({us_date or '--'})、"
        f"韓國 ({kr_date or '--'})、日本 ({jp_date or '--'}) 所屬交易日或收盤時段不同（因歐美與亞洲時區及國定假日差異）。"
        "請勿將不同交易時段之漲跌幅直接當成同一時間點之同步行情！"
        if not is_time_synchronized
        else f"✅ 四國主要股市最新資料所屬交易日一致 ({next(iter(distinct_dates), '--')})；惟美股收盤時間為美東 16:00，與亞股盤中時段仍具時差。"
    )

    # 交叉風險判斷摘要 (Cross-Market Risk Signals)
    risk_flags: List[str] = []
    sox_pct = items_by_id["us_sox"].get("pct_change")
    vix_val = items_by_id["us_vix"].get("latest_value")
    usdtwd_pct = items_by_id["tw_usdtwd"].get("pct_change")
    usdkrw_pct = items_by_id["kr_usdkrw"].get("pct_change")
    sk_pct = items_by_id["kr_skhynix"].get("pct_change")

    if sox_pct is not None and sox_pct <= -2.0:
        risk_flags.append(f"美股費城半導體指數 (^SOX) 下跌 {sox_pct:+.2f}%，台韓半導體權值股短線承壓。")
    if vix_val is not None and vix_val >= 22.0:
        risk_flags.append(f"美股 VIX 波動率指數處於 {vix_val} 偏高水位，全球風險資產波動加劇。")
    if (usdtwd_pct is not None and usdtwd_pct >= 0.25) or (usdkrw_pct is not None and usdkrw_pct >= 0.35):
        risk_flags.append(
            f"亞幣出現走貶訊號（USD/TWD {usdtwd_pct or 0:+.2f}%、USD/KRW {usdkrw_pct or 0:+.2f}%），留意國際資金自台韓股市匯出壓力。"
        )
    if sk_pct is not None and abs(sk_pct) >= 2.5:
        risk_flags.append(f"韓國 AI 記憶體指標 SK海力士 (000660.KS) 單日波動達 {sk_pct:+.2f}%，可作為 AI 硬體供應鏈先行情緒觀察。")

    if not risk_flags:
        risk_flags.append("目前台、美、韓、日主要股匯市指標未出現極端單日共振賣壓，維持常規技術面與家庭現金底線控管。")

    return {
        "fetched_at": fetched_iso,
        "us_dst_info": get_us_dst_info(),
        "synchronization_check": {
            "is_same_trading_date": is_time_synchronized,
            "market_as_of_dates": {
                "TW": tw_date,
                "US": us_date,
                "KR": kr_date,
                "JP": jp_date,
            },
            "warning_zh": sync_warning_zh,
        },
        "cross_market_risk_notes_zh": risk_flags,
        "markets": grouped,
    }
