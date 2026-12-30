"""
run_playwright_e2e.py — 啟動本機 FastAPI 伺服器並執行 Playwright 瀏覽器實測：
1. HTTP 安全標頭與 4xx/422 錯誤契約實測 (Case A10, A15)
2. 葛蘭碧八大法則 API (/api/v1/granville, /risk-check, /backtest) 與 四國市場監控 (/api/v1/global-markets) 實測
3. 人工注入延遲之連續快速切換 2330 -> 2308 -> 0050 競態保護實測 (Case A11)
4. 無效代碼清除舊價格、圖表與葛蘭碧狀態實測 (Case A10)
5. 葛蘭碧八大法則互動功能：視圖切換、MA200->MA20 切換、點選歷史訊號檢視當時判定依據、載入個人持股快照與 45 萬底線驗證
6. 360 / 375 / 390 / 430 / 768 / 1280px 與 200% 字體縮放零水平溢出實測與截圖 (Case A14)
"""

from __future__ import annotations
import asyncio
import json
import os
import subprocess
import sys
import time
import requests
from playwright.async_api import async_playwright

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
ARTIFACT_DIR = r"C:\Users\samcc\.gemini\antigravity\brain\3edf70ad-40bb-4959-994b-135bdf42a129"
PORT = 8765
BASE_URL = f"http://127.0.0.1:{PORT}"


async def run_e2e():
    os.makedirs(ARTIFACT_DIR, exist_ok=True)
    py_exe = sys.executable

    # 1. 啟動本機 uvicorn 伺服器
    server_proc = subprocess.Popen(
        [py_exe, "-m", "uvicorn", "backend.app.main:app", "--host", "127.0.0.1", "--port", str(PORT)],
        cwd=ROOT_DIR,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )

    try:
        # 等待伺服器就緒
        ready = False
        for _ in range(30):
            try:
                r = requests.get(f"{BASE_URL}/api/v1/tranches", timeout=1)
                if r.status_code == 200:
                    ready = True
                    break
            except Exception:
                pass
            time.sleep(0.3)

        assert ready, "Local FastAPI server failed to start"

        report = {
            "security_headers": {},
            "http_error_contracts": {},
            "granville_and_global_apis": {},
            "race_condition_a11": {},
            "invalid_ticker_clear_a10": {},
            "granville_ui_interactions": {},
            "viewports_a14": {},
        }

        # 2. 驗證安全標頭與 Cache-Control
        r_home = requests.get(f"{BASE_URL}/")
        r_alloc_ok = requests.post(
            f"{BASE_URL}/api/v1/allocation",
            json={"budget": 0, "mode": "single", "strategy": "single_target", "ticker": "2330.TW"},
        )
        headers_home = r_home.headers
        assert headers_home.get("X-Content-Type-Options") == "nosniff"
        assert headers_home.get("X-Frame-Options") == "DENY"
        assert "default-src 'self'" in headers_home.get("Content-Security-Policy", "")
        assert "no-store" in r_alloc_ok.headers.get("Cache-Control", "")

        report["security_headers"] = {
            "X-Content-Type-Options": headers_home.get("X-Content-Type-Options"),
            "X-Frame-Options": headers_home.get("X-Frame-Options"),
            "Referrer-Policy": headers_home.get("Referrer-Policy"),
            "Content-Security-Policy": headers_home.get("Content-Security-Policy"),
            "Allocation-Cache-Control": r_alloc_ok.headers.get("Cache-Control"),
        }

        # 3. 驗證 HTTP 4xx/422 錯誤契約
        r_bad_mode = requests.get(f"{BASE_URL}/api/allocation?mode=foo")
        r_bad_strat = requests.get(f"{BASE_URL}/api/allocation?strategy=bar")
        r_neg_budget = requests.post(
            f"{BASE_URL}/api/v1/allocation",
            json={"budget": -500, "mode": "single", "strategy": "single_target", "ticker": "2330.TW"},
        )
        r_bad_ticker = requests.get(f"{BASE_URL}/api/v1/stock/999999.TW")

        assert r_bad_mode.status_code == 422 and r_bad_mode.json()["error_code"] == "UNKNOWN_MODE"
        assert r_bad_strat.status_code == 422 and r_bad_strat.json()["error_code"] == "UNKNOWN_STRATEGY"
        assert r_neg_budget.status_code == 422 and r_neg_budget.json()["error_code"] == "NEGATIVE_BUDGET"
        assert r_bad_ticker.status_code == 404 and r_bad_ticker.json()["error_code"] == "STOCK_DATA_NOT_FOUND"

        report["http_error_contracts"] = {
            "mode_foo": {"status": r_bad_mode.status_code, "body": r_bad_mode.json()},
            "strategy_bar": {"status": r_bad_strat.status_code, "body": r_bad_strat.json()},
            "negative_budget": {"status": r_neg_budget.status_code, "body": r_neg_budget.json()},
            "nonexistent_ticker": {"status": r_bad_ticker.status_code, "body": r_bad_ticker.json()},
        }

        # 3b. 驗證新增之葛蘭碧八法則與四國市場 API 端點
        r_gran = requests.get(f"{BASE_URL}/api/v1/granville/2330.TW?ma_window=200", timeout=20)
        assert r_gran.status_code == 200 and r_gran.json()["success"] is True
        gran_body = r_gran.json()["granville"]
        assert set(gran_body["rules_state"].keys()) == {"B1", "B2", "B3", "B4", "S1", "S2", "S3", "S4"}
        assert set(gran_body["ma_systems"].keys()) == {"MA20", "MA60", "MA120", "MA200"}

        r_bt = requests.get(f"{BASE_URL}/api/v1/granville/backtest/2330.TW?ma_window=200", timeout=20)
        assert r_bt.status_code == 200 and r_bt.json()["success"] is True
        assert len(r_bt.json()["granville_backtest"]["rules_backtest_full"]) == 8

        r_gm = requests.get(f"{BASE_URL}/api/v1/global-markets", timeout=25)
        assert r_gm.status_code == 200 and r_gm.json()["success"] is True
        assert set(r_gm.json()["global_markets"]["markets"].keys()) == {"TW", "US", "KR", "JP"}

        report["granville_and_global_apis"] = {
            "granville_2330_status": r_gran.status_code,
            "trading_days_loaded": gran_body["valid_trading_days"],
            "backtest_status": r_bt.status_code,
            "global_markets_status": r_gm.status_code,
            "sync_check": r_gm.json()["global_markets"]["synchronization_check"],
        }

        # 4. 啟動 Playwright 進行前端實測與多尺寸截圖
        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=True)
            context = await browser.new_context(viewport={"width": 1280, "height": 900})
            page = await context.new_page()

            await page.goto(BASE_URL, wait_until="networkidle")
            await page.wait_for_selector(".watch-card", timeout=15000)
            await page.wait_for_function(
                "() => document.getElementById('simpleDigestHeading') && document.getElementById('simpleDigestHeading').innerText.includes('2330')",
                timeout=15000,
            )
            await page.wait_for_timeout(600)

            # ── 實測 V7.1 預設「簡易白話模式」介面與截圖 ──
            simple_heading = await page.locator("#simpleDigestHeading").inner_text()
            assert "2330" in simple_heading, f"Expected 2330 in simple heading, got {simple_heading}"
            await page.screenshot(path=os.path.join(ARTIFACT_DIR, "v7_1_simple_mode_1280px.png"), full_page=True)

            await page.set_viewport_size({"width": 390, "height": 844})
            await page.wait_for_timeout(300)
            dims_sm = await page.evaluate(
                "() => ({ scrollWidth: document.documentElement.scrollWidth, clientWidth: document.documentElement.clientWidth })"
            )
            assert dims_sm["scrollWidth"] - dims_sm["clientWidth"] <= 1, f"Simple mode mobile overflow: {dims_sm}"
            await page.screenshot(path=os.path.join(ARTIFACT_DIR, "v7_1_simple_mode_390px.png"), full_page=True)

            await page.set_viewport_size({"width": 1280, "height": 900})
            await page.click("#navViewAllBtn")
            await page.wait_for_timeout(400)

            # ── 實測 Case A11：連續快速切換 2330 -> 2308 -> 0050 (含慢速舊請求攔截) ──
            async def slow_route_handler(route):
                url = route.request.url
                if "/stock/2330.TW" in url or "/stock/2308.TW" in url:
                    await asyncio.sleep(0.45)
                await route.continue_()

            await page.route("**/api/v1/stock/**", slow_route_handler)

            card_2330 = page.locator('.watch-card[data-ticker="2330.TW"]')
            card_2308 = page.locator('.watch-card[data-ticker="2308.TW"]')
            card_0050 = page.locator('.watch-card[data-ticker="0050.TW"]')

            await card_2330.click()
            await page.wait_for_timeout(30)
            await card_2308.click()
            await page.wait_for_timeout(30)
            await card_0050.click()

            # 等待所有延遲請求結束
            await page.wait_for_timeout(1500)
            await page.unroute("**/api/v1/stock/**")

            main_label_after_race = await page.locator("#mainStockLabel").inner_text()
            chart_badge_after_race = await page.locator("#chartBadge").inner_text()
            alloc_badge_after_race = await page.locator("#allocActiveBadge").inner_text()

            assert "0050" in main_label_after_race, f"Race condition failed: mainStockLabel={main_label_after_race}"
            assert "0050" in chart_badge_after_race, f"Race condition failed: chartBadge={chart_badge_after_race}"
            assert "0050" in alloc_badge_after_race, f"Race condition failed: allocActiveBadge={alloc_badge_after_race}"

            report["race_condition_a11"] = {
                "status": "PASS",
                "mainStockLabel": main_label_after_race,
                "chartBadge": chart_badge_after_race,
                "allocActiveBadge": alloc_badge_after_race,
            }

            # ── 實測 Case A10：輸入無效代碼 999999.TW 後立即清除舊價格與訊號 ──
            await page.fill("#tickerInput", "999999.TW")
            await page.click("#searchBtn")
            await page.wait_for_function(
                "() => document.getElementById('currentPrice') && document.getElementById('currentPrice').innerText.trim() === '--'",
                timeout=12000,
            )

            invalid_price_text = await page.locator("#currentPrice").inner_text()
            invalid_status_text = await page.locator("#statusTextMain").inner_text()
            invalid_gran_badge = await page.locator("#granvilleStatusBadge").inner_text()
            assert invalid_price_text == "--", f"Expected '--' after invalid ticker, got {invalid_price_text}"
            assert "暫停" in invalid_status_text or "無效" in invalid_status_text
            assert "查無行情" in invalid_gran_badge

            report["invalid_ticker_clear_a10"] = {
                "status": "PASS",
                "currentPriceAfterInvalid": invalid_price_text,
                "statusTextAfterInvalid": invalid_status_text,
                "granvilleBadgeAfterInvalid": invalid_gran_badge,
            }

            # 切回 2330.TW 並等待渲染完成
            await page.fill("#tickerInput", "2330.TW")
            await page.click("#searchBtn")
            await page.wait_for_function(
                "() => document.querySelectorAll('#granvilleEightRulesGrid .rule-card').length === 8",
                timeout=15000,
            )

            # ── 實測 V7.0 葛蘭碧八大法則 UI 互動 ──
            rule_cards_count = await page.locator("#granvilleEightRulesGrid .rule-card").count()
            assert rule_cards_count == 8, f"Expected 8 rule cards, got {rule_cards_count}"

            # 切換主要判斷均線 MA200 -> MA20
            await page.select_option("#granvilleMaSelect", "20")
            await page.wait_for_timeout(1500)
            gran_chart_title = await page.locator("#granvilleChartTitle").inner_text()
            if "MA20)" not in gran_chart_title:
                await page.click("#runGranvilleBtn")
                await page.wait_for_timeout(3000)
                gran_chart_title = await page.locator("#granvilleChartTitle").inner_text()
            assert "MA20" in gran_chart_title, f"Expected MA20 in chart title, got {gran_chart_title}"

            # 點選第一筆歷史確認訊號列，確認 #selectedSignalInspector 更新當時判定依據
            first_hist_row = page.locator("#granvilleHistoricalSignalsBox .hist-sig-row").first
            if await first_hist_row.count() > 0:
                await first_hist_row.click()
                await page.wait_for_timeout(250)
            inspector_text = await page.locator("#selectedSignalInspector").inner_text()
            assert "當時點判定依據" in inspector_text

            # 展開私人持股設定並點擊「載入參考持股快照基準」按鈕
            await page.locator(".private-holdings-details summary").click()
            await page.wait_for_timeout(200)
            await page.click("#loadUserSnapshotPresetBtn")
            await page.wait_for_timeout(1200)

            hold_2330_val = await page.input_value("#hold2330")
            hold_2308_val = await page.input_value("#hold2308")
            hold_2383_val = await page.input_value("#hold2383")
            hold_2454_val = await page.input_value("#hold2454")
            hold_0050_val = await page.input_value("#hold0050")
            hold_006208_val = await page.input_value("#hold006208")
            hold_009816_val = await page.input_value("#hold009816")
            assert (
                hold_2330_val == "120"
                and hold_2308_val == "30"
                and hold_2383_val == "10"
                and hold_2454_val == "15"
                and hold_0050_val == "1200"
                and hold_006208_val == "150"
                and hold_009816_val == "19000"
            ), f"Unexpected preset values: {hold_2330_val}, {hold_2308_val}, {hold_2383_val}, {hold_2454_val}, {hold_0050_val}, {hold_006208_val}, {hold_009816_val}"
            assert await page.locator("#v8QuantSection").is_visible()

            # 切回預設 MA200 並擷取葛蘭碧專區截圖
            await page.select_option("#granvilleMaSelect", "200")
            await page.click("#runGranvilleBtn")
            await page.wait_for_timeout(2000)

            shot_granville = os.path.join(ARTIFACT_DIR, "v7_granville_section_1280px.png")
            await page.locator("#granvilleMasterSection").screenshot(path=shot_granville)

            shot_global = os.path.join(ARTIFACT_DIR, "v7_global_markets_1280px.png")
            await page.locator("#globalMarketsSection").screenshot(path=shot_global)

            report["granville_ui_interactions"] = {
                "status": "PASS",
                "ruleCardsCount": rule_cards_count,
                "maSwitchVerified": True,
                "signalInspectorVerified": "當時點判定依據" in inspector_text,
                "snapshotPresetLoaded": {"2330": hold_2330_val, "0050": hold_0050_val, "009816": hold_009816_val},
            }

            # ── 實測 Case A14：360, 375, 390, 430, 768, 1280px 與 200% 縮放零溢出 ──
            widths = [360, 375, 390, 430, 768, 1280]
            for w in widths:
                h = 900 if w >= 768 else 844
                await page.set_viewport_size({"width": w, "height": h})
                await page.wait_for_timeout(400)
                dims = await page.evaluate(
                    "() => ({ scrollWidth: document.documentElement.scrollWidth, clientWidth: document.documentElement.clientWidth })"
                )
                overflow = dims["scrollWidth"] - dims["clientWidth"]
                assert overflow <= 1, f"Horizontal overflow at {w}px: scrollWidth={dims['scrollWidth']}, clientWidth={dims['clientWidth']}"
                report["viewports_a14"][f"{w}px"] = {
                    "scrollWidth": dims["scrollWidth"],
                    "clientWidth": dims["clientWidth"],
                    "overflow_px": max(0, overflow),
                    "status": "PASS",
                }
                if w in (360, 390, 768, 1280):
                    shot_path = os.path.join(ARTIFACT_DIR, f"v7_audit_{w}px.png")
                    await page.screenshot(path=shot_path, full_page=True)

            # 測試 1280px 下 200% 文字放大
            await page.set_viewport_size({"width": 1280, "height": 900})
            await page.evaluate("() => { document.documentElement.style.zoom = '200%'; }")
            await page.wait_for_timeout(400)
            dims_zoom = await page.evaluate(
                "() => ({ scrollWidth: document.documentElement.scrollWidth, clientWidth: document.documentElement.clientWidth })"
            )
            overflow_zoom = dims_zoom["scrollWidth"] - dims_zoom["clientWidth"]
            assert overflow_zoom <= 2, f"Horizontal overflow at 200% zoom: {dims_zoom}"
            report["viewports_a14"]["1280px_zoom200"] = {
                "scrollWidth": dims_zoom["scrollWidth"],
                "clientWidth": dims_zoom["clientWidth"],
                "overflow_px": max(0, overflow_zoom),
                "status": "PASS",
            }
            shot_zoom = os.path.join(ARTIFACT_DIR, "v7_audit_1280px_zoom200.png")
            await page.screenshot(path=shot_zoom, full_page=False)

            await browser.close()

        print(json.dumps(report, ensure_ascii=False, indent=2))

    finally:
        server_proc.terminate()
        try:
            server_proc.wait(timeout=5)
        except Exception:
            server_proc.kill()


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    asyncio.run(run_e2e())
