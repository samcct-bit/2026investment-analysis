/**
 * app.js — 台股投資研究與家庭風險保護輔助工具 V6.0 前端核心邏輯
 * 稽核強化重點：
 * 1. 請求序號 (Sequence ID) + AbortController 雙重保護 (Case A11)：快速切換 2330 -> 2308 -> 0050 絕不被舊回應覆蓋。
 * 2. 零 inline onclick 字串拼接、全面採 textContent / escapeHtml + addEventListener (Case A15)。
 * 3. 私人家庭現金與持股僅存於本機 localStorage 並以 POST Body 傳送，絕不寫入 URL Query。
 * 4. 合法 RSI=0 正常顯示 0.00，不誤判為缺值；無效代碼或請求失敗立即清除舊價格、圖表與訊號 (Case A4, A10)。
 */

document.addEventListener("DOMContentLoaded", () => {
    // ── 全域圖表實例 ──
    let priceChartInstance = null;
    let volumeChartInstance = null;
    let rsiChartInstance = null;

    // ── 全域狀態與競態保護序號 (Case A11) ──
    let activeTicker = "2330.TW";
    let isCurrentTickerValid = true;
    let watchlistCache = [];
    let latestLedgerState = null;

    let currentStockReqId = 0;
    let currentStockAbortCtrl = null;

    let currentAllocReqId = 0;
    let currentAllocAbortCtrl = null;

    const STORAGE_KEY = "v6_private_household_cfg";

    // ── DOM 元素參照 ──
    const tickerInput = document.getElementById("tickerInput");
    const searchBtn = document.getElementById("searchBtn");
    const refreshBtn = document.getElementById("refreshBtn");

    // Provenance Bar
    const provSnapshotId = document.getElementById("provSnapshotId");
    const provAsOfDate = document.getElementById("provAsOfDate");
    const provMarketTime = document.getElementById("provMarketTime");
    const provMarketStatus = document.getElementById("provMarketStatus");
    const provCacheTime = document.getElementById("provCacheTime");
    const provQualityStatus = document.getElementById("provQualityStatus");

    // Watchlist
    const watchlistGrid = document.getElementById("watchlistGrid");
    const watchlistUpdateBadge = document.getElementById("watchlistUpdateBadge");

    // Household & Tranches
    const householdGateBadge = document.getElementById("householdGateBadge");
    const confirmedCashInput = document.getElementById("confirmedCashInput");
    const cashDateInput = document.getElementById("cashDateInput");
    const unsettledInput = document.getElementById("unsettledInput");
    const otherReservesInput = document.getElementById("otherReservesInput");
    const emergencyFloorInput = document.getElementById("emergencyFloorInput");
    const minCommInput = document.getElementById("minCommInput");
    const slippageBpsInput = document.getElementById("slippageBpsInput");

    const hold2330 = document.getElementById("hold2330");
    const hold2308 = document.getElementById("hold2308");
    const hold2383 = document.getElementById("hold2383");
    const hold2454 = document.getElementById("hold2454");
    const hold0050 = document.getElementById("hold0050");
    const hold006208 = document.getElementById("hold006208");
    const hold009816 = document.getElementById("hold009816");
    const roundingModeSelect = document.getElementById("roundingModeSelect");
    const maxSingleEqPct = document.getElementById("maxSingleEqPct");
    const maxSingleAssetPct = document.getElementById("maxSingleAssetPct");

    const applyHouseholdBtn = document.getElementById("applyHouseholdBtn");
    const clearHouseholdBtn = document.getElementById("clearHouseholdBtn");
    const resetTranchesBtn = document.getElementById("resetTranchesBtn");
    const trancheSummaryBar = document.getElementById("trancheSummaryBar");
    const trancheListContainer = document.getElementById("trancheListContainer");

    // Metric Cards
    const mainStockLabel = document.getElementById("mainStockLabel");
    const currentPriceEl = document.getElementById("currentPrice");
    const currentPrice0050El = document.getElementById("currentPrice0050");
    const latestDateEl = document.getElementById("latestDate");
    const ma20PriceEl = document.getElementById("ma20Price");
    const diff20El = document.getElementById("diff20");
    const ma20Price0050El = document.getElementById("ma20Price0050");
    const diff20_0050El = document.getElementById("diff20_0050");
    const ma50PriceEl = document.getElementById("ma50Price");
    const diff50El = document.getElementById("diff50");
    const ma60InfoEl = document.getElementById("ma60Info");
    const ma50Price0050El = document.getElementById("ma50Price0050");
    const diff50_0050El = document.getElementById("diff50_0050");
    const rsiValueEl = document.getElementById("rsiValue");
    const rsiLabelEl = document.getElementById("rsiLabel");
    const rsiValue0050El = document.getElementById("rsiValue0050");
    const rsiLabel0050El = document.getElementById("rsiLabel0050");

    const scoreCardTitleMain = document.getElementById("scoreCardTitleMain");
    const scoreValueMain = document.getElementById("scoreValueMain");
    const scoreRingPathMain = document.getElementById("scoreRingPathMain");
    const signalLightMain = document.getElementById("signalLightMain");
    const statusTextMain = document.getElementById("statusTextMain");

    const scoreValue0050 = document.getElementById("scoreValue0050");
    const scoreRingPath0050 = document.getElementById("scoreRingPath0050");
    const signalLight0050 = document.getElementById("signalLight0050");
    const statusText0050 = document.getElementById("statusText0050");

    // Sentiment, Chart, AI Report
    const sentimentContent = document.getElementById("sentimentContent");
    const sentimentSummaryBadge = document.getElementById("sentimentSummaryBadge");
    const chartBadge = document.getElementById("chartBadge");
    const volumeSubLabel = document.getElementById("volumeSubLabel");
    const aiReportBox = document.getElementById("aiReportBox");
    const aiTargetTag = document.getElementById("aiTargetTag");
    const scoreBreakdownBox = document.getElementById("scoreBreakdownBox");

    // Allocation Calculator
    const budgetInput = document.getElementById("budgetInput");
    const strategySelect = document.getElementById("strategySelect");
    const modeSelect = document.getElementById("modeSelect");
    const calcBtn = document.getElementById("calcBtn");
    const calcResultsBox = document.getElementById("calcResultsBox");
    const allocActiveBadge = document.getElementById("allocActiveBadge");

    // Exposure & Backtest
    const exposureStatusBadge = document.getElementById("exposureStatusBadge");
    const exposureContentBox = document.getElementById("exposureContentBox");
    const backtestTickerBadge = document.getElementById("backtestTickerBadge");
    const backtestContentBox = document.getElementById("backtestContentBox");

    // ── 安全字串跳脫輔助函式 (防止 XSS) ──
    function escapeHtml(raw) {
        if (raw === null || raw === undefined) return "";
        return String(raw)
            .replace(/&/g, "&amp;")
            .replace(/</g, "&lt;")
            .replace(/>/g, "&gt;")
            .replace(/"/g, "&quot;")
            .replace(/'/g, "&#39;");
    }

    function formatNumber(val, decimals = 2) {
        if (val === null || val === undefined || val === "" || !Number.isFinite(Number(val))) {
            return "--";
        }
        return Number(val).toFixed(decimals);
    }

    function formatIntTwd(val) {
        if (val === null || val === undefined || val === "" || !Number.isFinite(Number(val))) {
            return "--";
        }
        return Math.round(Number(val)).toLocaleString("zh-TW");
    }

    // ── 讀取與儲存本機私人設定 (localStorage) ──
    function loadPrivateConfigFromStorage() {
        try {
            const raw = localStorage.getItem(STORAGE_KEY);
            if (!raw) return;
            const cfg = JSON.parse(raw);
            if (cfg.confirmed_cash_twd !== undefined && cfg.confirmed_cash_twd !== null && cfg.confirmed_cash_twd !== "") {
                confirmedCashInput.value = cfg.confirmed_cash_twd;
            }
            if (cfg.cash_as_of_date) cashDateInput.value = cfg.cash_as_of_date;
            if (cfg.unsettled_commitments_twd !== undefined) unsettledInput.value = cfg.unsettled_commitments_twd;
            if (cfg.other_reserves_twd !== undefined) otherReservesInput.value = cfg.other_reserves_twd;
            if (cfg.emergency_fund_floor_twd !== undefined) emergencyFloorInput.value = cfg.emergency_fund_floor_twd;
            if (cfg.min_commission_twd !== undefined) minCommInput.value = cfg.min_commission_twd;
            if (cfg.slippage_bps !== undefined) slippageBpsInput.value = cfg.slippage_bps;

            if (cfg.holdings) {
                if (cfg.holdings["2330"] !== undefined) hold2330.value = cfg.holdings["2330"];
                if (cfg.holdings["2308"] !== undefined) hold2308.value = cfg.holdings["2308"];
                if (hold2383 && cfg.holdings["2383"] !== undefined) hold2383.value = cfg.holdings["2383"];
                if (hold2454 && cfg.holdings["2454"] !== undefined) hold2454.value = cfg.holdings["2454"];
                if (cfg.holdings["0050"] !== undefined) hold0050.value = cfg.holdings["0050"];
                if (cfg.holdings["006208"] !== undefined) hold006208.value = cfg.holdings["006208"];
                if (cfg.holdings["009816"] !== undefined) hold009816.value = cfg.holdings["009816"];
            }
            if (cfg.rounding_mode) roundingModeSelect.value = cfg.rounding_mode;
            if (cfg.max_single_eq_pct) maxSingleEqPct.value = cfg.max_single_eq_pct;
            if (cfg.max_single_asset_pct) maxSingleAssetPct.value = cfg.max_single_asset_pct;
        } catch (err) {
            console.warn("無法讀取本機私人設定:", err);
        }
    }

    function getPrivateConfigFromInputs() {
        const cashRaw = confirmedCashInput.value.trim();
        const confirmedCash = cashRaw === "" ? null : Number(cashRaw);

        const holdingsMap = {};
        let hasAnyHolding = false;
        const pairs = [
            ["2330", hold2330.value],
            ["2308", hold2308.value],
            ["2383", hold2383 ? hold2383.value : ""],
            ["2454", hold2454 ? hold2454.value : ""],
            ["0050", hold0050.value],
            ["006208", hold006208.value],
            ["009816", hold009816.value],
        ];
        pairs.forEach(([code, val]) => {
            const trimmed = String(val || "").trim();
            if (trimmed !== "" && Number.isFinite(Number(trimmed)) && Number(trimmed) >= 0) {
                holdingsMap[code] = Math.floor(Number(trimmed));
                if (holdingsMap[code] > 0) hasAnyHolding = true;
            }
        });

        const policy = {};
        if (maxSingleEqPct.value.trim() !== "" && Number.isFinite(Number(maxSingleEqPct.value))) {
            policy.max_single_stock_pct_of_equity = Number(maxSingleEqPct.value);
        }
        if (maxSingleAssetPct.value.trim() !== "" && Number.isFinite(Number(maxSingleAssetPct.value))) {
            policy.max_single_stock_pct_of_total_assets = Number(maxSingleAssetPct.value);
        }

        return {
            confirmed_cash_twd: (confirmedCash !== null && Number.isFinite(confirmedCash)) ? confirmedCash : null,
            cash_as_of_date: cashDateInput.value || "2026-11-05",
            unsettled_commitments_twd: Number(unsettledInput.value) || 0,
            other_reserves_twd: Number(otherReservesInput.value) || 0,
            emergency_fund_floor_twd: Number(emergencyFloorInput.value) || 450000,
            min_commission_twd: Math.max(1, parseInt(minCommInput.value, 10) || 1),
            slippage_bps: Math.max(0, Number(slippageBpsInput.value) || 0),
            holdings: hasAnyHolding ? holdingsMap : null,
            rounding_mode: roundingModeSelect.value || "per_holding_floor",
            concentration_policy: Object.keys(policy).length > 0 ? policy : null,
            max_single_eq_pct: maxSingleEqPct.value.trim(),
            max_single_asset_pct: maxSingleAssetPct.value.trim(),
        };
    }

    function savePrivateConfigToStorage() {
        const cfg = getPrivateConfigFromInputs();
        try {
            localStorage.setItem(STORAGE_KEY, JSON.stringify(cfg));
        } catch (err) {
            console.warn("無法寫入 localStorage:", err);
        }
        return cfg;
    }

    // ── 視覺分數圓環更新 ──
    function getScoreVisuals(score) {
        if (score === null || score === undefined || !Number.isFinite(Number(score))) {
            return { color: "#64748b", light: "⛔" };
        }
        if (score >= 75) return { color: "#10b981", light: "🟢" };
        if (score >= 60) return { color: "#3b82f6", light: "🔵" };
        if (score >= 40) return { color: "#f59e0b", light: "🟡" };
        return { color: "#ef4444", light: "🔴" };
    }

    function setGaugeRing(pathEl, score, color) {
        if (!pathEl) return;
        const maxOffset = 283;
        const safeScore = Math.max(0, Math.min(100, Number(score) || 0));
        const offset = maxOffset - (safeScore / 100) * maxOffset;
        pathEl.style.strokeDashoffset = offset;
        pathEl.style.stroke = color;
    }

    function updateDiffBadge(el, val, prefix = "乖離 ") {
        if (!el) return;
        if (val === null || val === undefined || !Number.isFinite(Number(val))) {
            el.textContent = `${prefix}--`;
            el.className = "card-sub";
            return;
        }
        const num = Number(val);
        const sign = num > 0 ? "+" : "";
        el.textContent = `${prefix}${sign}${num.toFixed(2)}%`;
        el.className = "card-sub " + (num > 0 ? "diff-positive" : num < 0 ? "diff-negative" : "");
    }

    // ── 當無效代碼或行情失敗時，立即清除舊價格、圖表與訊號 (Case A10) ──
    function invalidateStaleDashboardState(badTicker, errorMsg) {
        isCurrentTickerValid = false;
        mainStockLabel.textContent = `${badTicker} (無效或查無行情)`;
        currentPriceEl.textContent = "--";
        latestDateEl.textContent = "最後交易日: -- (舊資料已清除)";
        ma20PriceEl.textContent = "--";
        diff20El.textContent = "乖離 --";
        ma50PriceEl.textContent = "--";
        diff50El.textContent = "50MA乖離 --";
        ma60InfoEl.textContent = "60MA(季線): --";
        rsiValueEl.textContent = "--";
        rsiLabelEl.textContent = "資料失效";

        scoreCardTitleMain.textContent = `${badTicker} 狀態`;
        scoreValueMain.textContent = "--";
        setGaugeRing(scoreRingPathMain, 0, "#ef4444");
        signalLightMain.textContent = "⛔";
        statusTextMain.textContent = "查無行情・暫停評估";

        provSnapshotId.textContent = "INVALIDATED";
        provAsOfDate.textContent = "--";
        provMarketTime.textContent = "--";
        provMarketStatus.textContent = "行情抓取失敗";
        provQualityStatus.textContent = "⛔ 已攔截";
        provQualityStatus.style.color = "#f87171";

        if (priceChartInstance) { priceChartInstance.destroy(); priceChartInstance = null; }
        if (volumeChartInstance) { volumeChartInstance.destroy(); volumeChartInstance = null; }
        if (rsiChartInstance) { rsiChartInstance.destroy(); rsiChartInstance = null; }

        aiReportBox.innerHTML = `<div class="error-banner-box">⛔ <strong>行情載入失敗：</strong>${escapeHtml(errorMsg)}<br>系統已清除先前標的之價格、圖表與技術訊號，並停用單一標的試算，避免誤用舊報價。</div>`;
        scoreBreakdownBox.innerHTML = "";
        calcResultsBox.innerHTML = `<div class="error-banner-box">⛔ 目前選中標的 (${escapeHtml(badTicker)}) 無有效市場行情，已停用試算功能。請輸入有效代碼（例如 2330.TW）或點選上方五大預設觀察標的。</div>`;
        if (typeof invalidateGranvilleState === "function") {
            invalidateGranvilleState(badTicker, errorMsg);
        }
    }

    // ── 1. 載入五大預設觀察標的與市場情緒 (/api/v1/watchlist) ──
    async function loadWatchlistOverview(forceRefresh = false) {
        try {
            watchlistUpdateBadge.textContent = forceRefresh ? "強制同步中..." : "同步中...";
            const url = `/api/v1/watchlist${forceRefresh ? "?force_refresh=true" : ""}`;
            const resp = await fetch(url);
            const result = await resp.json();
            if (!resp.ok || !result.success) {
                throw new Error(result.message || result.detail || "無法載入觀察清單");
            }

            watchlistCache = result.watchlist || [];
            renderWatchlistCards(watchlistCache);
            if (typeof updateSimpleHoldingsPnlStrip === "function") {
                updateSimpleHoldingsPnlStrip();
            }

            const item0050 = watchlistCache.find((x) => x.code === "0050" || x.ticker === "0050.TW");
            if (item0050) {
                update0050ComparisonBar(item0050);
            }

            if (result.sentiment_data) {
                renderMarketSentiment(result.sentiment_data);
            }

            const snapTime = result.global_snapshot_at ? result.global_snapshot_at.slice(11, 19) : "剛剛";
            watchlistUpdateBadge.textContent = `快照時間 ${snapTime}`;
        } catch (err) {
            console.error("Watchlist Error:", err);
            watchlistUpdateBadge.textContent = "同步異常";
            watchlistGrid.innerHTML = `<div class="error-banner-box">⚠️ 無法載入五大預設觀察標的：${escapeHtml(err.message)}</div>`;
        }
    }

    function renderWatchlistCards(items) {
        watchlistGrid.innerHTML = "";
        if (!items || items.length === 0) {
            watchlistGrid.innerHTML = `<div class="error-banner-box">暫無觀察標的資料</div>`;
            return;
        }

        items.forEach((item) => {
            const isSelected = item.ticker.toUpperCase() === activeTicker.toUpperCase();
            const score = item.signal ? item.signal.score : 0;
            const statusText = item.signal ? item.signal.status : "--";
            const vis = getScoreVisuals(score);

            const diff20Num = Number(item.diff_20_pct || 0);
            const diff20Sign = diff20Num > 0 ? "+" : "";
            const diff20Class = diff20Num > 0 ? "diff-positive" : diff20Num < 0 ? "diff-negative" : "";
            const tagClass = item.category === "核心權值股" ? "tag-stock" : "tag-etf";

            // 正確處理 RSI=0 (Case A4)
            const rsiStr = (item.rsi !== null && item.rsi !== undefined && Number.isFinite(Number(item.rsi)))
                ? Number(item.rsi).toFixed(1)
                : "--";

            const card = document.createElement("div");
            card.className = `watch-card ${isSelected ? "active-watch-card" : ""}`;
            card.dataset.ticker = item.ticker;
            card.setAttribute("role", "option");
            card.setAttribute("tabindex", "0");
            card.setAttribute("aria-selected", isSelected ? "true" : "false");

            card.innerHTML = `
                <div class="watch-card-top">
                    <div class="watch-title-group">
                        <span class="watch-code">${escapeHtml(item.code)}</span>
                        <span class="watch-name">${escapeHtml(item.name)}</span>
                    </div>
                    <span class="watch-tag ${tagClass}">${escapeHtml(item.tag)}</span>
                </div>
                <div class="watch-price-row">
                    <span class="watch-price">$${formatNumber(item.current_price, 2)}</span>
                    <span class="watch-diff ${diff20Class}">月線 ${diff20Sign}${diff20Num.toFixed(2)}%</span>
                </div>
                <div class="watch-metrics-mini">
                    <span>20MA: <strong>${formatNumber(item.ma_20, 1)}</strong></span>
                    <span>50MA: <strong>${formatNumber(item.ma_50, 1)}</strong></span>
                    <span>RSI14: <strong>${rsiStr}</strong></span>
                </div>
                <div class="watch-score-bar-wrap">
                    <div class="watch-score-bar" style="width: ${Math.min(100, Math.max(0, score))}%; background: ${vis.color};"></div>
                </div>
                <div class="watch-footer">
                    <span class="watch-signal-text">${vis.light} ${escapeHtml(statusText)}</span>
                    <span class="watch-score-pill" style="color: ${vis.color}; border-color: ${vis.color}55;">規則分 ${score}</span>
                </div>
            `;

            const onSelect = () => selectTargetTicker(item.ticker);
            card.addEventListener("click", onSelect);
            card.addEventListener("keydown", (e) => {
                if (e.key === "Enter" || e.key === " ") {
                    e.preventDefault();
                    onSelect();
                }
            });

            watchlistGrid.appendChild(card);
        });
    }

    function update0050ComparisonBar(data0050) {
        currentPrice0050El.textContent = `$${formatNumber(data0050.current_price, 2)}`;
        ma20Price0050El.textContent = formatNumber(data0050.ma_20, 2);
        updateDiffBadge(diff20_0050El, data0050.diff_20_pct, "乖離 ");

        ma50Price0050El.textContent = formatNumber(data0050.ma_50, 2);
        updateDiffBadge(diff50_0050El, data0050.diff_50_pct, "50MA乖離 ");

        const rsi0050 = data0050.rsi;
        rsiValue0050El.textContent = (rsi0050 !== null && rsi0050 !== undefined && Number.isFinite(Number(rsi0050)))
            ? Number(rsi0050).toFixed(2)
            : "--";
        if (rsi0050 !== null && rsi0050 !== undefined) {
            if (rsi0050 < 30) {
                rsiValue0050El.style.color = "#10b981";
                rsiLabel0050El.textContent = "超賣條件 (<30)";
            } else if (rsi0050 > 70) {
                rsiValue0050El.style.color = "#ef4444";
                rsiLabel0050El.textContent = "超買條件 (>70)";
            } else {
                rsiValue0050El.style.color = "#94a3b8";
                rsiLabel0050El.textContent = "中性區間";
            }
        }

        if (data0050.signal) {
            const sc = data0050.signal.score;
            const vis = getScoreVisuals(sc);
            scoreValue0050.textContent = sc;
            scoreValue0050.style.color = vis.color;
            statusText0050.textContent = data0050.signal.status;
            signalLight0050.textContent = vis.light;
            setGaugeRing(scoreRingPath0050, sc, vis.color);
        }
    }

    // ── 2. 切換選中標的 (含競態保護 Case A11) ──
    function selectTargetTicker(tickerSymbol, forceRefresh = false) {
        let clean = String(tickerSymbol || "2330.TW").trim().toUpperCase();
        if (/^\d{4,6}[A-Z]?$/.test(clean)) {
            clean += ".TW";
        }
        activeTicker = clean;
        tickerInput.value = clean;

        document.querySelectorAll(".watch-card").forEach((card) => {
            const isMatch = card.dataset.ticker === clean;
            card.classList.toggle("active-watch-card", isMatch);
            card.setAttribute("aria-selected", isMatch ? "true" : "false");
        });

        fetchStockDataAndSync(clean, forceRefresh);
    }

    async function fetchStockDataAndSync(ticker, forceRefresh = false) {
        // 遞增請求序號並取消前一筆未完成之請求 (Case A11)
        const reqId = ++currentStockReqId;
        if (currentStockAbortCtrl) {
            currentStockAbortCtrl.abort();
        }
        currentStockAbortCtrl = new AbortController();

        statusTextMain.textContent = "同步行情中...";
        chartBadge.textContent = `${ticker} (載入中)`;

        try {
            const url = `/api/v1/stock/${encodeURIComponent(ticker)}${forceRefresh ? "?force_refresh=true" : ""}`;
            const resp = await fetch(url, { signal: currentStockAbortCtrl.signal });
            const result = await resp.json();

            // 若已有更新的請求發出，直接丟棄本次舊回應！
            if (reqId !== currentStockReqId) {
                return;
            }

            if (!resp.ok || !result.success) {
                const errMsg = result.message || result.detail || `無法載入 ${ticker} (HTTP ${resp.status})`;
                invalidateStaleDashboardState(ticker, errMsg);
                return;
            }

            isCurrentTickerValid = true;
            const data = result.data;
            updateProvenanceBar(data);
            updateMainStockMetrics(data);
            renderAllCharts(data);

            aiTargetTag.textContent = `${data.code} ${data.name}｜${result.model_version || "rule-v6.0.0"}`;
            aiReportBox.innerHTML = result.ai_report || "無報告內容";
            renderScoreBreakdown(data.signal);

            allocActiveBadge.textContent = `當前試算標的：${data.code} ${data.name}`;

            // 同步更新零股試算、回測面板與葛蘭碧八大法則套件
            fetchAllocationCalculation();
            fetchBacktestReport(data.ticker);
            if (typeof fetchGranvilleSuite === "function") {
                fetchGranvilleSuite(data.ticker, forceRefresh);
            }
            if (typeof fetchV8QuantSuite === "function") {
                fetchV8QuantSuite(data.ticker, forceRefresh);
            }
        } catch (err) {
            if (err.name === "AbortError") {
                return; // 被新請求正常取消
            }
            if (reqId !== currentStockReqId) {
                return;
            }
            invalidateStaleDashboardState(ticker, err.message || "網路連線異常");
        }
    }

    function updateProvenanceBar(data) {
        const prov = data.provenance || {};
        const dq = data.data_quality || {};
        provSnapshotId.textContent = data.snapshot_id || "--";
        provAsOfDate.textContent = `${prov.as_of || data.latest_date || "--"}${prov.is_carried_over ? " (休市沿用最後交易日)" : ""}`;
        provMarketTime.textContent = `${prov.market_time ? prov.market_time.replace("T", " ").slice(0, 19) : "--"} (${prov.market_timezone || "Asia/Taipei"})`;
        provMarketStatus.textContent = `${prov.status_label_zh || prov.market_status || "--"}`;
        provCacheTime.textContent = prov.cached_at ? `${prov.cached_at.slice(11, 19)} (TTL ${prov.cache_ttl_sec || 300}s)` : "--";

        if (data.data_quality_status === "OK" && !dq.has_corporate_action_warning) {
            provQualityStatus.textContent = `✅ 通過 (${dq.valid_trading_days || 0} 交易日)`;
            provQualityStatus.style.color = "#34d399";
        } else {
            provQualityStatus.textContent = `⚠️ ${data.data_quality_status || "資料品質警示"}`;
            provQualityStatus.style.color = "#fbbf24";
        }

        if (prov.volume_reconciliation_note) {
            volumeSubLabel.textContent = `📦 成交量範圍：${prov.volume_scope || "一般交易＋盤中零股"}（註：${prov.volume_reconciliation_note}）`;
        }
    }

    function updateMainStockMetrics(data) {
        mainStockLabel.textContent = `${data.code} ${data.name}`;
        scoreCardTitleMain.textContent = `${data.code} 規則偏離分`;
        currentPriceEl.textContent = `$${formatNumber(data.current_price, 2)}`;
        latestDateEl.textContent = `最後交易日: ${data.latest_date || "--"}`;

        ma20PriceEl.textContent = formatNumber(data.ma_20, 2);
        updateDiffBadge(diff20El, data.diff_20_pct, "月線乖離 ");

        ma50PriceEl.textContent = formatNumber(data.ma_50, 2);
        updateDiffBadge(diff50El, data.diff_50_pct, "50日均線乖離 ");
        if (data.ma_60 !== null && data.ma_60 !== undefined) {
            const d60 = Number(data.diff_60_pct || 0);
            const s60 = d60 > 0 ? "+" : "";
            ma60InfoEl.textContent = `60日季線: ${formatNumber(data.ma_60, 2)} (${s60}${d60.toFixed(2)}%)`;
        } else {
            ma60InfoEl.textContent = "60日季線: 資料未滿60日";
        }

        // 嚴格處理合法 RSI=0 (Case A4)
        const rsi = data.rsi;
        if (rsi !== null && rsi !== undefined && Number.isFinite(Number(rsi))) {
            rsiValueEl.textContent = Number(rsi).toFixed(2);
            if (data.rsi_status === "FLAT_NEUTRAL") {
                rsiValueEl.style.color = "#94a3b8";
                rsiLabelEl.textContent = "價格持平 (中性 50，非買點)";
            } else if (rsi < 30) {
                rsiValueEl.style.color = "#10b981";
                rsiLabelEl.textContent = "超賣條件 (<30，可能續跌)";
            } else if (rsi > 70) {
                rsiValueEl.style.color = "#ef4444";
                rsiLabelEl.textContent = "超買條件 (>70)";
            } else {
                rsiValueEl.style.color = "#f8fafc";
                rsiLabelEl.textContent = "Wilder 14期中性區間";
            }
        } else {
            rsiValueEl.textContent = "--";
            rsiValueEl.style.color = "#94a3b8";
            rsiLabelEl.textContent = `資料不足 (${data.rsi_status || "INSUFFICIENT_DATA"})`;
        }

        if (data.signal) {
            const sc = data.signal.score;
            const vis = getScoreVisuals(sc);
            scoreValueMain.textContent = sc;
            scoreValueMain.style.color = vis.color;
            statusTextMain.textContent = data.signal.status;
            signalLightMain.textContent = vis.light;
            setGaugeRing(scoreRingPathMain, sc, vis.color);
        }

        chartBadge.textContent = `${data.ticker} (${data.name}) ｜ as_of ${data.latest_date}`;
    }

    function renderScoreBreakdown(sig) {
        const comps = (sig && (sig.components || sig.components_breakdown)) || [];
        if (!sig || comps.length === 0) {
            scoreBreakdownBox.innerHTML = "";
            return;
        }
        const rows = comps.map((c) => {
            const pts = c.points !== undefined ? c.points : c.points_awarded;
            const sign = Number(pts) >= 0 ? "+" : "";
            return `
                <tr>
                    <td>${escapeHtml(c.name || c.factor)}</td>
                    <td><code>${escapeHtml(String(c.input_value ?? "--"))}</code></td>
                    <td>${escapeHtml(c.rule_applied || c.rule_triggered)}</td>
                    <td style="text-align:right; font-weight:700;">${sign}${escapeHtml(pts)} / ${escapeHtml(c.max_points)}</td>
                </tr>
            `;
        }).join("");

        scoreBreakdownBox.innerHTML = `
            <div class="breakdown-title">🔍 可重現規則計分拆解 (${escapeHtml(sig.model_version || "rule-v6.0.0")}｜計算時間 ${escapeHtml((sig.computed_at || "").slice(0, 19))})</div>
            <div class="table-scroll-wrap">
                <table class="audit-table">
                    <thead>
                        <tr>
                            <th>評估因子</th>
                            <th>輸入數值</th>
                            <th>觸發規則條件</th>
                            <th style="text-align:right;">得分 / 上限</th>
                        </tr>
                    </thead>
                    <tbody>${rows}</tbody>
                </table>
            </div>
        `;
    }

    // ── 3. 市場情緒正交三因子雷達渲染 ──
    function renderMarketSentiment(sentData) {
        const ind = (sentData && (sentData.details || sentData.indicators)) || null;
        if (!sentData || !ind) {
            sentimentContent.innerHTML = `<div class="error-banner-box">無法載入跨市場情緒指標</div>`;
            return;
        }
        const orthoScore = sentData.score ?? (sentData.sentiment_model && sentData.sentiment_model.orthogonal_score) ?? 0;
        const legacyScore = sentData.legacy_v5_score_for_audit ?? (sentData.sentiment_model && sentData.sentiment_model.legacy_v5_score_for_audit) ?? 0;

        sentimentSummaryBadge.textContent = `正交情緒調整 (${orthoScore > 0 ? "+" : ""}${orthoScore} 分 / 狀態: ${sentData.status || "OK"})`;

        const cards = [];
        const pushCard = (title, valStr, changeNum, subNote, asOfStr) => {
            const hasChange = changeNum !== null && changeNum !== undefined && Number.isFinite(Number(changeNum));
            const cNum = hasChange ? Number(changeNum) : 0;
            const cColor = !hasChange ? "#94a3b8" : cNum > 0 ? "#ef4444" : cNum < 0 ? "#10b981" : "#94a3b8";
            const cSign = cNum > 0 ? "+" : "";
            cards.push(`
                <div class="sent-card">
                    <div class="sent-card-title">${escapeHtml(title)}</div>
                    <div class="sent-card-val">${escapeHtml(valStr)}</div>
                    <div class="sent-card-chg" style="color:${cColor};">
                        ${hasChange ? `${cSign}${cNum.toFixed(2)}%` : ""} ${escapeHtml(subNote)}
                    </div>
                    <div class="sent-card-meta">as_of: ${escapeHtml(asOfStr || "--")}</div>
                </div>
            `);
        };

        if (ind.sox) pushCard("費城半導體 (^SOX)", formatNumber(ind.sox.price ?? ind.sox.close, 2), ind.sox.pct_change ?? ind.sox.change_pct, "Bucket1 美股半導體", ind.sox.as_of);
        if (ind.tsm_adr) pushCard("台積電 ADR (TSM)", `$${formatNumber(ind.tsm_adr.price ?? ind.tsm_adr.close, 2)}`, ind.tsm_adr.pct_change ?? ind.tsm_adr.change_pct, "Bucket1 美股半導體", ind.tsm_adr.as_of);
        if (ind.n225) pushCard("日經225 (^N225)", formatNumber(ind.n225.price ?? ind.n225.close, 0), ind.n225.pct_change ?? ind.n225.change_pct, "Bucket2 日韓股市", ind.n225.as_of);
        if (ind.ks11) pushCard("韓國 KOSPI (^KS11)", formatNumber(ind.ks11.price ?? ind.ks11.close, 2), ind.ks11.pct_change ?? ind.ks11.change_pct, "Bucket2 日韓股市", ind.ks11.as_of);
        if (ind.usdtwd) {
            const fxDir = (sentData.factors && sentData.factors.tw_fx_and_flow_bucket && sentData.factors.tw_fx_and_flow_bucket.usdtwd_direction_zh) || "數值上升=台幣相對美元走貶";
            pushCard("USD/TWD 美元兌新台幣", formatNumber(ind.usdtwd.price ?? ind.usdtwd.rate, 3), ind.usdtwd.pct_change ?? ind.usdtwd.change_pct, fxDir, ind.usdtwd.as_of);
        }
        const instInfo = ind.institutional_info;
        if (instInfo && instInfo.total_net_buy_billion_twd !== null && instInfo.total_net_buy_billion_twd !== undefined) {
            const bVal = instInfo.total_net_buy_billion_twd;
            pushCard(
                `證交所三大法人 (${instInfo.market_scope || "上市"})`,
                `${bVal >= 0 ? "+" : ""}${formatNumber(bVal, 2)} 億`,
                null,
                instInfo.dedup_note || "官方合計列(不重複計入外資自營)",
                instInfo.as_of_date
            );
        } else {
            pushCard("證交所三大法人 (上市)", "暫無/休市", null, "缺值時不給正面加分", "--");
        }

        sentimentContent.innerHTML = `
            <div class="sentiment-grid">${cards.join("")}</div>
            <div class="sentiment-audit-note">
                <span>📐 <strong>正交三因子調整分：${orthoScore > 0 ? "+" : ""}${orthoScore} 分</strong>（範圍 -10 ~ +10；已將高相關之費半與台積電 ADR 合併為單一美股半導體桶，消除舊版 V5 得分 ${legacyScore > 0 ? "+" : ""}${legacyScore} 分之重複加權）</span>
            </div>
        `;
    }

    // ── 4. 繪製三層圖表 (Price + Bollinger + MA20/50/60, Volume, Wilder RSI-14) ──
    function renderAllCharts(data) {
        const history = data.history || [];
        if (history.length === 0) return;

        const labels = history.map((d) => d.date);
        const closes = history.map((d) => d.close);
        const ma20s = history.map((d) => d.ma20 ?? d.ma_20);
        const ma50s = history.map((d) => d.ma50 ?? d.ma_50);
        const ma60s = history.map((d) => d.ma60 ?? d.ma_60);
        const bbUpper = history.map((d) => d.upper_band ?? d.bb_upper);
        const bbLower = history.map((d) => d.lower_band ?? d.bb_lower);
        const volumes = history.map((d) => d.volume);
        const rsis = history.map((d) => d.rsi);

        const volColors = history.map((d, i) => {
            if (i === 0) return "rgba(59, 130, 246, 0.5)";
            return d.close >= history[i - 1].close
                ? "rgba(239, 68, 68, 0.55)"
                : "rgba(16, 185, 129, 0.55)";
        });

        const priceCtx = document.getElementById("stockChart").getContext("2d");
        if (priceChartInstance) priceChartInstance.destroy();
        priceChartInstance = new Chart(priceCtx, {
            type: "line",
            data: {
                labels,
                datasets: [
                    {
                        label: `${data.code} 收盤價`,
                        data: closes,
                        borderColor: "#3b82f6",
                        borderWidth: 2,
                        pointRadius: 0,
                        tension: 0.12,
                        order: 1,
                    },
                    {
                        label: "MA20 (20日均線/月線)",
                        data: ma20s,
                        borderColor: "#10b981",
                        borderWidth: 1.5,
                        borderDash: [4, 4],
                        pointRadius: 0,
                        fill: false,
                        order: 2,
                    },
                    {
                        label: "MA50 (50日均線)",
                        data: ma50s,
                        borderColor: "#f59e0b",
                        borderWidth: 1.5,
                        pointRadius: 0,
                        fill: false,
                        order: 3,
                    },
                    {
                        label: "MA60 (60日季線)",
                        data: ma60s,
                        borderColor: "#a855f7",
                        borderWidth: 1.3,
                        borderDash: [2, 2],
                        pointRadius: 0,
                        fill: false,
                        order: 4,
                    },
                    {
                        label: "布林上軌 (20,2σ)",
                        data: bbUpper,
                        borderColor: "rgba(148, 163, 184, 0.35)",
                        borderWidth: 1,
                        pointRadius: 0,
                        fill: false,
                        order: 5,
                    },
                    {
                        label: "布林下軌 (20,2σ)",
                        data: bbLower,
                        borderColor: "rgba(148, 163, 184, 0.35)",
                        backgroundColor: "rgba(148, 163, 184, 0.06)",
                        borderWidth: 1,
                        pointRadius: 0,
                        fill: "-1",
                        order: 6,
                    },
                ],
            },
            options: {
                responsive: true,
                maintainAspectRatio: false,
                interaction: { mode: "index", intersect: false },
                plugins: {
                    legend: {
                        position: "top",
                        labels: { color: "#cbd5e1", font: { size: 11 }, boxWidth: 12 },
                    },
                },
                scales: {
                    x: { display: false },
                    y: {
                        grid: { color: "rgba(255,255,255,0.05)" },
                        ticks: { color: "#94a3b8", font: { size: 10 } },
                    },
                },
            },
        });

        const volCtx = document.getElementById("volumeChart").getContext("2d");
        if (volumeChartInstance) volumeChartInstance.destroy();
        volumeChartInstance = new Chart(volCtx, {
            type: "bar",
            data: {
                labels,
                datasets: [{ label: "成交量(股)", data: volumes, backgroundColor: volColors, borderRadius: 2 }],
            },
            options: {
                responsive: true,
                maintainAspectRatio: false,
                plugins: { legend: { display: false } },
                scales: {
                    x: { display: false },
                    y: {
                        grid: { color: "rgba(255,255,255,0.04)" },
                        ticks: {
                            color: "#64748b",
                            font: { size: 9 },
                            callback: (v) => (v >= 1e6 ? (v / 1e6).toFixed(0) + "M" : v >= 1e3 ? (v / 1e3).toFixed(0) + "K" : v),
                        },
                    },
                },
            },
        });

        const rsiCtx = document.getElementById("rsiChart").getContext("2d");
        if (rsiChartInstance) rsiChartInstance.destroy();
        rsiChartInstance = new Chart(rsiCtx, {
            type: "line",
            data: {
                labels,
                datasets: [
                    {
                        label: "Wilder RSI(14)",
                        data: rsis,
                        borderColor: "#a78bfa",
                        borderWidth: 1.5,
                        pointRadius: 0,
                        fill: false,
                    },
                    {
                        label: "30 超賣線",
                        data: new Array(labels.length).fill(30),
                        borderColor: "rgba(239,68,68,0.45)",
                        borderWidth: 1,
                        borderDash: [4, 4],
                        pointRadius: 0,
                        fill: false,
                    },
                    {
                        label: "70 超買線",
                        data: new Array(labels.length).fill(70),
                        borderColor: "rgba(245,158,11,0.45)",
                        borderWidth: 1,
                        borderDash: [4, 4],
                        pointRadius: 0,
                        fill: false,
                    },
                ],
            },
            options: {
                responsive: true,
                maintainAspectRatio: false,
                plugins: { legend: { display: false } },
                scales: {
                    x: {
                        grid: { display: false },
                        ticks: { color: "#64748b", font: { size: 9 }, maxTicksLimit: 8 },
                    },
                    y: {
                        min: 0,
                        max: 100,
                        grid: { color: "rgba(255,255,255,0.04)" },
                        ticks: { color: "#64748b", font: { size: 9 }, stepSize: 30 },
                    },
                },
            },
        });
    }

    // ── 5. 四階段額度狀態機管理 (/api/v1/tranches) ──
    async function loadTranchesState() {
        try {
            const resp = await fetch("/api/v1/tranches");
            const result = await resp.json();
            if (resp.ok && result.success && result.ledger) {
                latestLedgerState = result.ledger;
                renderTranchesPanel(result.ledger);
            }
        } catch (err) {
            console.error("Tranches Load Error:", err);
        }
    }

    function renderTranchesPanel(ledger) {
        if (!ledger) return;
        const execTotal = ledger.cumulative_executed_twd ?? ledger.total_executed_twd ?? 0;
        const activeTid = (ledger.tranches || []).find((t) => ["AVAILABLE", "PLANNED_DRAFT", "REDUCED"].includes(t.status))?.tranche_id || "全數結案";
        trancheSummaryBar.innerHTML = `
            <div class="tranche-sum-grid">
                <span>狀態版本: <strong>v${ledger.state_version}</strong></span>
                <span>總額度上限: <strong>$${formatIntTwd(ledger.total_plan_cap_twd)}</strong></span>
                <span>已確認執行: <strong style="color:#f59e0b;">$${formatIntTwd(execTotal)}</strong></span>
                <span>計畫剩餘上限: <strong style="color:#10b981;">$${formatIntTwd(ledger.remaining_plan_budget_twd)}</strong></span>
                <span>當前開放階段: <strong>${escapeHtml(activeTid)}</strong></span>
            </div>
        `;

        trancheListContainer.innerHTML = "";
        (ledger.tranches || []).forEach((t) => {
            const card = document.createElement("div");
            card.className = `tranche-card status-${t.status.toLowerCase()}`;

            const statusBadgeMap = {
                AVAILABLE: "🟢 開放評估",
                READY: "🟢 開放評估",
                PLANNED_DRAFT: "🔵 已試算草稿 (未扣額度)",
                PLANNED: "🔵 已試算草稿 (未扣額度)",
                EXECUTED: "✅ 已手動確認成交",
                DEFERRED: "⏸️ 已延期",
                REDUCED: "🔉 已縮減上限",
                CANCELLED: "🚫 已取消",
                LOCKED: "🔒 待前階段完成",
            };

            const remCap = Math.max(0, Number(t.effective_cap_twd || 0) - Number(t.executed_amount_twd || 0));
            const condSummary = t.entry_condition_zh || t.condition_summary || "";

            card.innerHTML = `
                <div class="tranche-card-head">
                    <strong>${escapeHtml(t.name)}</strong>
                    <span class="tranche-status-pill">${escapeHtml(statusBadgeMap[t.status] || t.status)}</span>
                </div>
                <div class="tranche-card-meta">
                    <span>階段上限(含費): <strong>$${formatIntTwd(t.effective_cap_twd)}</strong></span>
                    <span>已執行: <strong>$${formatIntTwd(t.executed_amount_twd)}</strong></span>
                    <span>剩餘可用: <strong>$${formatIntTwd(remCap)}</strong></span>
                </div>
                <div class="tranche-cond-text">📌 規則條件：${escapeHtml(condSummary)}</div>
            `;

            const btnRow = document.createElement("div");
            btnRow.className = "tranche-action-row";

            if (t.status !== "CANCELLED" && t.status !== "EXECUTED" && remCap > 0) {
                const confirmBtn = document.createElement("button");
                confirmBtn.type = "button";
                confirmBtn.className = "mini-btn confirm-exec-btn touch-target";
                confirmBtn.textContent = "✅ 手動登記實際成交";
                confirmBtn.addEventListener("click", () => handleManualTrancheConfirm({ ...t, remaining_cap_twd: remCap }));
                btnRow.appendChild(confirmBtn);

                const deferBtn = document.createElement("button");
                deferBtn.type = "button";
                deferBtn.className = "mini-btn touch-target";
                deferBtn.textContent = "⏸️ 延期";
                deferBtn.addEventListener("click", () => handleTrancheModify(t.tranche_id, "DEFER"));
                btnRow.appendChild(deferBtn);

                const cancelBtn = document.createElement("button");
                cancelBtn.type = "button";
                cancelBtn.className = "mini-btn danger-mini-btn touch-target";
                cancelBtn.textContent = "🚫 取消本批";
                cancelBtn.addEventListener("click", () => handleTrancheModify(t.tranche_id, "CANCEL"));
                btnRow.appendChild(cancelBtn);
            } else {
                const restoreBtn = document.createElement("button");
                restoreBtn.type = "button";
                restoreBtn.className = "mini-btn touch-target";
                restoreBtn.textContent = "🔄 恢復階段";
                restoreBtn.addEventListener("click", () => handleTrancheModify(t.tranche_id, "RESTORE"));
                btnRow.appendChild(restoreBtn);
            }

            card.appendChild(btnRow);
            trancheListContainer.appendChild(card);
        });
    }

    async function handleManualTrancheConfirm(tranche) {
        const cfg = getPrivateConfigFromInputs();
        if (cfg.confirmed_cash_twd === null) {
            alert("請先在左側填寫「已確認可動用現金」，系統才能驗證緊急預備金底線 (450,000元) 並記錄成交。");
            return;
        }
        const defaultAmt = tranche.planned_amount_twd > 0 ? tranche.planned_amount_twd : Math.min(5000, tranche.remaining_cap_twd);
        const inputStr = prompt(
            `手動確認登記【${tranche.name}】實際成交總金額（含手續費，上限 ${tranche.remaining_cap_twd} 元）：`,
            String(defaultAmt)
        );
        if (inputStr === null) return;
        const amt = parseInt(inputStr, 10);
        if (!Number.isFinite(amt) || amt <= 0) {
            alert("請輸入大於 0 的有效整數金額。");
            return;
        }

        const expectedVersion = latestLedgerState ? latestLedgerState.state_version : 1;
        const idemKey = `manual-${tranche.tranche_id}-v${expectedVersion}-${amt}`;

        try {
            const resp = await fetch("/api/v1/tranches/confirm", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({
                    tranche_id: tranche.tranche_id,
                    executed_amount_twd: amt,
                    expected_version: expectedVersion,
                    idempotency_key: idemKey,
                    confirmed_cash_twd: cfg.confirmed_cash_twd,
                    unsettled_commitments_twd: cfg.unsettled_commitments_twd,
                    other_reserves_twd: cfg.other_reserves_twd,
                    note: "使用者於前端手動確認成交",
                }),
            });
            const res = await resp.json();
            if (!resp.ok || !res.success) {
                alert(`無法記錄成交：${res.message || res.code || "驗證未通過"}`);
            }
            if (res.ledger) {
                latestLedgerState = res.ledger;
                renderTranchesPanel(res.ledger);
            }
            fetchAllocationCalculation();
        } catch (err) {
            alert(`請求異常：${err.message}`);
        }
    }

    async function handleTrancheModify(trancheId, action) {
        const expectedVersion = latestLedgerState ? latestLedgerState.state_version : 1;
        try {
            const resp = await fetch("/api/v1/tranches/modify", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({
                    tranche_id: trancheId,
                    action,
                    expected_version: expectedVersion,
                    reason: `使用者手動執行 ${action}`,
                }),
            });
            const res = await resp.json();
            if (res.ledger) {
                latestLedgerState = res.ledger;
                renderTranchesPanel(res.ledger);
            }
            fetchAllocationCalculation();
        } catch (err) {
            console.error("Tranche Modify Error:", err);
        }
    }

    // ── 6. 執行零股試算與家庭風險檢核 (POST /api/v1/allocation) ──
    async function fetchAllocationCalculation() {
        if (!isCurrentTickerValid && strategySelect.value === "single_target") {
            return;
        }

        const reqId = ++currentAllocReqId;
        if (currentAllocAbortCtrl) {
            currentAllocAbortCtrl.abort();
        }
        currentAllocAbortCtrl = new AbortController();

        const cfg = savePrivateConfigToStorage();
        const rawBudget = budgetInput.value.trim();
        const budgetVal = rawBudget === "" ? NaN : Number(rawBudget);
        const modeVal = modeSelect.value;
        const strategyVal = strategySelect.value;

        calcResultsBox.innerHTML = `
            <div class="loading-spinner">
                <div class="spinner"></div>
                <span>正在執行家庭現金底線、交易費用與零股配置試算...</span>
            </div>
        `;

        try {
            const payload = {
                budget: budgetVal,
                mode: modeVal,
                strategy: strategyVal,
                ticker: activeTicker,
                confirmed_cash_twd: cfg.confirmed_cash_twd,
                cash_as_of_date: cfg.cash_as_of_date,
                unsettled_commitments_twd: cfg.unsettled_commitments_twd,
                other_reserves_twd: cfg.other_reserves_twd,
                emergency_fund_floor_twd: cfg.emergency_fund_floor_twd,
                total_investment_budget_cap_twd: 100000,
                enforce_household_gate: true,
                holdings: cfg.holdings,
                concentration_policy: cfg.concentration_policy,
                fee_schedule: {
                    min_commission_twd: cfg.min_commission_twd,
                    slippage_bps: cfg.slippage_bps,
                },
            };

            const resp = await fetch("/api/v1/allocation", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify(payload),
                signal: currentAllocAbortCtrl.signal,
            });
            const result = await resp.json();

            if (reqId !== currentAllocReqId) return;

            if (!resp.ok || !result.success) {
                const detailMsg = result.message || (typeof result.detail === "string" ? result.detail : JSON.stringify(result.detail)) || "輸入參數驗證失敗";
                calcResultsBox.innerHTML = `
                    <div class="error-banner-box">
                        ⛔ <strong>試算參數錯誤 (HTTP ${resp.status})：</strong>${escapeHtml(detailMsg)}
                    </div>
                `;
                return;
            }

            if (result.household_gate) {
                updateHouseholdGateBadge(result.household_gate);
                if (result.household_gate.ledger_summary) {
                    latestLedgerState = result.household_gate.ledger_summary;
                    renderTranchesPanel(latestLedgerState);
                }
            }

            renderAllocationResults(result);

            if (result.exposure_comparison) {
                renderExposureComparison(result.exposure_comparison);
            } else {
                fetchStandaloneExposure();
            }
        } catch (err) {
            if (err.name === "AbortError") return;
            if (reqId !== currentAllocReqId) return;
            calcResultsBox.innerHTML = `<div class="error-banner-box">⚠️ 試算請求異常：${escapeHtml(err.message)}</div>`;
        }
    }

    function updateHouseholdGateBadge(gate) {
        if (!gate) return;
        if (gate.is_approved_for_action) {
            householdGateBadge.textContent = `✅ 通過現金底線｜本批上限 $${formatIntTwd(gate.max_allowable_outlay_twd)}`;
            householdGateBadge.style.background = "rgba(16, 185, 129, 0.2)";
            householdGateBadge.style.color = "#34d399";
        } else {
            householdGateBadge.textContent = `🛑 暫緩：${gate.gate_status}`;
            householdGateBadge.style.background = "rgba(239, 68, 68, 0.2)";
            householdGateBadge.style.color = "#f87171";
        }
    }

    function renderAllocationResults(data) {
        const items = data.items || [];
        const gate = data.household_gate || {};
        const fs = data.fee_schedule || {};

        const gateAlertClass = gate.is_approved_for_action ? "gate-alert-ok" : "gate-alert-warn";
        const itemCards = items.map((item) => {
            const sc = item.signal ? item.signal.score : 0;
            const vis = getScoreVisuals(sc);
            const hasShares = item.shares > 0;
            const mathOnly = item.math_calculator_only || {};

            return `
                <div class="alloc-item-card ${hasShares ? "alloc-item-active" : "alloc-item-muted"}">
                    <div class="alloc-item-header">
                        <div>
                            <span class="alloc-code">${escapeHtml(item.code)}</span>
                            <span class="alloc-name">${escapeHtml(item.name)}</span>
                            <span class="watch-tag ${item.category === "核心權值股" ? "tag-stock" : "tag-etf"}">${escapeHtml(item.tag)}</span>
                        </div>
                        <span class="alloc-score-badge" style="color:${vis.color}; border-color:${vis.color}55;">
                            ${vis.light} 規則分 ${sc}
                        </span>
                    </div>
                    <div class="alloc-role-note">${escapeHtml(item.role_label)}</div>
                    <div class="alloc-stats-grid">
                        <div class="alloc-stat-box">
                            <span class="stat-lbl">受保護核准股數</span>
                            <strong class="stat-val" style="color:${hasShares ? "#10b981" : "#94a3b8"};">${item.shares} 股</strong>
                        </div>
                        <div class="alloc-stat-box">
                            <span class="stat-lbl">參考收盤價 (as_of ${escapeHtml(item.as_of || "--")})</span>
                            <strong class="stat-val">$${formatNumber(item.price, 2)}</strong>
                        </div>
                        <div class="alloc-stat-box">
                            <span class="stat-lbl">股票成交價金 (未含費)</span>
                            <strong class="stat-val">$${formatNumber(item.raw_gross_amount, 2)}</strong>
                        </div>
                        <div class="alloc-stat-box">
                            <span class="stat-lbl">手續費 + 滑價緩衝</span>
                            <strong class="stat-val">$${formatIntTwd(item.commission_fee_twd + item.slippage_buffer_twd)}</strong>
                        </div>
                        <div class="alloc-stat-box">
                            <span class="stat-lbl">含費用總支出成本</span>
                            <strong class="stat-val" style="color:#60a5fa;">$${formatIntTwd(item.total_buy_cost_twd)}</strong>
                        </div>
                    </div>
                    ${(!hasShares && mathOnly.hypothetical_shares > 0) ? `
                        <div class="math-only-disclaimer">
                            🧮 <strong>純數學換算參考（非行動建議）：</strong>若單純以 $${formatIntTwd(mathOnly.hypothetical_budget_twd)} 除以現價含費換算為 ${mathOnly.hypothetical_shares} 股（含費 $${formatIntTwd(mathOnly.hypothetical_total_cost_twd)}），惟因目前規則分數或家庭現金未達標，系統建議維持 <strong>0 股（暫緩投入）</strong>。
                        </div>
                    ` : ""}
                </div>
            `;
        }).join("");

        calcResultsBox.innerHTML = `
            <div class="alloc-summary-banner ${gateAlertClass}">
                <div class="alloc-banner-top">
                    <div>
                        <h4>🛡️ 家庭現金底線與階段閘門檢核：${escapeHtml(gate.gate_status || "--")}</h4>
                        <p>${escapeHtml(gate.reason_zh || "")}</p>
                        <p class="methodology-subnote">📐 ${escapeHtml(data.strategy_methodology_note || "")}</p>
                    </div>
                    <div class="alloc-totals-box">
                        <div><span>擬試算預算上限：</span><strong>$${formatIntTwd(data.budget)}</strong></div>
                        <div><span>階段可支配上限 (${escapeHtml(gate.active_tranche_id || "T1")})：</span><strong>$${formatIntTwd(data.allocated_pool)}</strong></div>
                        <div><span>股票價金合計 (不含費)：</span><strong>$${formatNumber(data.total_gross_cost, 2)}</strong></div>
                        <div><span>手續費與滑價合計 (最低手續費 $${escapeHtml(fs.min_commission_twd || 1)} 元)：</span><strong>$${formatIntTwd(data.total_fee_and_slippage_twd)}</strong></div>
                        <div><span>本次總投入成本 (含全部費用)：</span><strong style="color:#10b981;">$${formatIntTwd(data.total_buy_cost_twd)}</strong></div>
                        <div><span>扣款後家庭剩餘現金：</span><strong>${data.remaining_household_cash_twd !== null && data.remaining_household_cash_twd !== undefined ? "$" + formatIntTwd(data.remaining_household_cash_twd) + " (底線 $450,000)" : "待確認家庭現金"}</strong></div>
                    </div>
                </div>
            </div>
            <div class="alloc-cards-container">
                ${itemCards}
            </div>
        `;
    }

    // ── 7. ETF 穿透曝險與加碼前後集中度比較面板 (/api/v1/exposure) ──
    async function fetchStandaloneExposure() {
        const cfg = getPrivateConfigFromInputs();
        try {
            const resp = await fetch("/api/v1/exposure", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({
                    holdings: cfg.holdings,
                    confirmed_cash_twd: cfg.confirmed_cash_twd,
                    rounding_mode: cfg.rounding_mode,
                    concentration_policy: cfg.concentration_policy,
                }),
            });
            const result = await resp.json();
            if (resp.ok && result.success && result.exposure) {
                renderExposureComparison({
                    before_allocation: result.exposure,
                    after_allocation: result.exposure,
                });
            }
        } catch (err) {
            console.error("Exposure Fetch Error:", err);
        }
    }

    function renderExposureComparison(comp) {
        const pre = comp.before_allocation;
        const post = comp.after_allocation || pre;
        if (!pre) return;

        const hasHoldings = pre.status === "OK" && (pre.active_equity_total_twd > 0 || (pre.positions && pre.positions.length > 0));
        const totalEqVal = pre.active_equity_total_twd ?? pre.equity_total_floor_twd ?? 0;

        exposureStatusBadge.textContent = hasHoldings
            ? `股票總市值 $${formatIntTwd(totalEqVal)} (${pre.rounding_mode === "per_holding_floor" ? "各部位整數捨去" : "精確加總"})`
            : "尚未輸入私人持股（顯示官方成分股基準表）";

        const topPre = pre.look_through_exposures || pre.lookthrough_top10 || [];
        const postMap = {};
        (post.look_through_exposures || post.lookthrough_top10 || []).forEach((r) => { postMap[r.code] = r; });

        const lookthroughRows = topPre.map((r) => {
            const pRow = postMap[r.code] || r;
            const eqBefore = r.pct_of_equity_portfolio ?? r.pct_of_equity;
            const eqAfter = pRow.pct_of_equity_portfolio ?? pRow.pct_of_equity;
            const astBefore = r.pct_of_total_confirmed_assets ?? r.pct_of_confirmed_assets;
            const astAfter = pRow.pct_of_total_confirmed_assets ?? pRow.pct_of_confirmed_assets;
            return `
                <tr>
                    <td><strong>${escapeHtml(r.code)} ${escapeHtml(r.name)}</strong></td>
                    <td style="text-align:right;">$${formatIntTwd(r.direct_value_twd)}</td>
                    <td style="text-align:right;">$${formatIntTwd(r.via_etf_value_twd ?? r.etf_indirect_value_twd)}</td>
                    <td style="text-align:right; font-weight:700;">$${formatIntTwd(r.total_lookthrough_value_twd)}</td>
                    <td style="text-align:right;">${formatNumber(eqBefore, 2)}% → <strong>${formatNumber(eqAfter, 2)}%</strong></td>
                    <td style="text-align:right;">${astBefore !== null && astBefore !== undefined ? `${formatNumber(astBefore, 2)}% → ${formatNumber(astAfter, 2)}%` : "待確認總資產"}</td>
                </tr>
            `;
        }).join("");

        const etfMeta = pre.etf_metadata || pre.etf_constituent_metadata || {};
        const etfMetaRows = ["0050", "006208", "009816"].map((code) => {
            const m = etfMeta[code] || {};
            const defaultName = code === "0050" ? "元大台灣50" : code === "006208" ? "富邦台50" : "凱基台灣TOP50";
            const defaultIdx = code === "009816" ? "臺灣指數公司特選臺灣TOP 50指數 (非臺灣50指數)" : "富時臺灣證券交易所臺灣50指數";
            return `
                <tr>
                    <td><strong>${code}</strong> (${escapeHtml(m.etf_name || m.name || defaultName)})</td>
                    <td>${escapeHtml(m.index_name || defaultIdx)}</td>
                    <td>${escapeHtml(m.as_of_date || "2026-11-03")}</td>
                    <td style="text-align:right;"><strong>${code === "0050" ? "58.87%" : code === "006208" ? "57.80%" : "40.66%"}</strong></td>
                    <td style="text-align:right;">${code === "0050" ? "2.34%" : code === "006208" ? "2.46%" : "2.47%"}</td>
                </tr>
            `;
        }).join("");

        const policyCheck = pre.policy_check || {};
        const policyNote = !policyCheck.is_policy_configured
            ? "🔍 集中度風險政策：尚未設定自訂上限（目前僅供觀察，系統不臆造未授權之硬性限制）"
            : policyCheck.has_violation
                ? `⛔ 集中度超標警示：${(policyCheck.violations || []).join("；")}`
                : "✅ 符合自訂集中度風險上限";

        exposureContentBox.innerHTML = `
            <div class="exposure-summary-bar">
                <span>📌 ${escapeHtml(policyNote)}</span>
                <span>台灣單一市場曝險：<strong>${hasHoldings ? "100.00% (高度集中於台股與半導體)" : "觀察清單 100% 台股"}</strong></span>
            </div>
            ${hasHoldings ? `
                <div class="table-scroll-wrap" style="margin-top:12px;">
                    <table class="audit-table">
                        <thead>
                            <tr>
                                <th>穿透成分標的</th>
                                <th style="text-align:right;">直接持股市值</th>
                                <th style="text-align:right;">透過三檔ETF間接持有</th>
                                <th style="text-align:right;">總穿透曝險金額</th>
                                <th style="text-align:right;">占股票部位 (加碼前→後)</th>
                                <th style="text-align:right;">占已確認資產 (加碼前→後)</th>
                            </tr>
                        </thead>
                        <tbody>${lookthroughRows}</tbody>
                    </table>
                </div>
            ` : `
                <div class="empty-holdings-hint">
                    💡 您尚未在上方展開「設定本機私人持股明細」。為保護隱私，公開頁面絕不預載任何真實家庭持股；展開填入股數並點選「套用本機風險設定」後，即可檢視直接持股＋三檔 ETF 穿透金額與加碼前後比例變化。
                </div>
            `}
            <div class="table-scroll-wrap" style="margin-top:14px;">
                <table class="audit-table">
                    <thead>
                        <tr>
                            <th>ETF 代碼與名稱</th>
                            <th>追蹤指數 (009816 與 0050/006208 不同)</th>
                            <th>官方成分權重資料日</th>
                            <th style="text-align:right;">2330 台積電權重</th>
                            <th style="text-align:right;">2308 台達電權重</th>
                        </tr>
                    </thead>
                    <tbody>${etfMetaRows}</tbody>
                </table>
            </div>
        `;
    }

    // ── 8. 時間序列回測與樣本外驗證面板 (/api/v1/backtest/{ticker}) ──
    async function fetchBacktestReport(ticker) {
        backtestTickerBadge.textContent = `${ticker} 回測對照`;
        try {
            const cfg = getPrivateConfigFromInputs();
            const url = `/api/v1/backtest/${encodeURIComponent(ticker)}?slippage_bps=${cfg.slippage_bps || 10}&min_commission_twd=${cfg.min_commission_twd || 1}`;
            const resp = await fetch(url);
            const result = await resp.json();
            if (!resp.ok || !result.success || !result.backtest) {
                backtestContentBox.innerHTML = `<div class="error-banner-box">無法載入回測報告</div>`;
                return;
            }
            renderBacktestPanel(result.backtest);
        } catch (err) {
            backtestContentBox.innerHTML = `<div class="error-banner-box">回測載入異常：${escapeHtml(err.message)}</div>`;
        }
    }

    function renderBacktestPanel(bt) {
        const list = bt.benchmarks_comparison || [];
        const rows = list.map((s) => {
            const ret = s.total_return_on_total_cash_pct ?? s.total_return_pct ?? 0;
            const nav = s.final_nav_twd ?? s.final_equity_twd ?? 0;
            const mdd = s.max_drawdown_pct ?? 0;
            const cashRatio = s.avg_cash_ratio_pct ?? s.average_cash_Drag_ratio_pct ?? 0;
            const tCount = s.trade_count ?? s.executed_trades_count ?? 0;
            const uCount = s.unfilled_or_blocked_count ?? s.unfilled_tranches_count ?? 0;
            const floorOk = (s.final_cash_twd ?? 450000) >= (s.emergency_floor_twd ?? 450000);
            return `
                <tr>
                    <td><strong>${escapeHtml(s.strategy_name_zh)}</strong></td>
                    <td style="text-align:right;">$${formatIntTwd(nav)}</td>
                    <td style="text-align:right; color:${ret >= 0 ? "#10b981" : "#ef4444"};">${ret >= 0 ? "+" : ""}${formatNumber(ret, 2)}% (10萬主動資金 ${formatNumber(s.return_on_100k_budget_pct, 2)}%)</td>
                    <td style="text-align:right; color:#f87171;">${formatNumber(mdd, 2)}%</td>
                    <td style="text-align:right;">${formatNumber(cashRatio, 1)}%</td>
                    <td style="text-align:right;">成交 ${tCount} 筆 / 未成交 ${uCount} 筆</td>
                    <td style="text-align:right;">${floorOk ? "✅ 守住 $450,000" : "⛔ 跌破"}</td>
                </tr>
            `;
        }).join("");

        const periods = bt.periods || {};
        const fullP = periods.full_period || {};
        const oosP = periods.out_of_sample_test_period || {};
        const fh = bt.fund_history_disclosure || {};

        backtestContentBox.innerHTML = `
            <div class="backtest-meta-bar">
                <span>📅 完整回測區間：<strong>${escapeHtml(fullP.start || "--")} ~ ${escapeHtml(fullP.end || "--")} (${fullP.days || 0} 交易日)</strong></span>
                <span>🔬 樣本外測試區間 (OOS 30%)：<strong>${escapeHtml(oosP.start || "--")} ~ ${escapeHtml(oosP.end || "--")} (${oosP.days || 0} 交易日)</strong></span>
            </div>
            <div class="table-scroll-wrap" style="margin-top:10px;">
                <table class="audit-table">
                    <thead>
                        <tr>
                            <th>策略名稱 (含手續費與滑價，次日成交)</th>
                            <th style="text-align:right;">期末總淨值 (含45萬預備金)</th>
                            <th style="text-align:right;">總資產報酬 (10萬預算報酬)</th>
                            <th style="text-align:right;">最大回撤 (MDD)</th>
                            <th style="text-align:right;">平均持現比例</th>
                            <th style="text-align:right;">成交筆數 / 未成交訊號</th>
                            <th style="text-align:right;">家庭緊急預備金底線</th>
                        </tr>
                    </thead>
                    <tbody>${rows}</tbody>
                </table>
            </div>
            <div class="backtest-honest-note">
                ⚖️ <strong>回測誠實揭露：</strong>${escapeHtml(bt.honest_evaluation_note_zh || "")}
                ${fh.note_zh ? `<br>📌 <strong>基金歷史長度說明：</strong>${escapeHtml(fh.note_zh)}` : ""}
            </div>
        `;
    }

    // ── 事件綁定 (零 inline onclick) ──
    searchBtn.addEventListener("click", () => {
        const val = tickerInput.value.trim();
        if (val) selectTargetTicker(val, false);
    });

    tickerInput.addEventListener("keypress", (e) => {
        if (e.key === "Enter") {
            const val = tickerInput.value.trim();
            if (val) selectTargetTicker(val, false);
        }
    });

    refreshBtn.addEventListener("click", () => {
        loadWatchlistOverview(true);
        selectTargetTicker(activeTicker, true);
    });

    applyHouseholdBtn.addEventListener("click", () => {
        savePrivateConfigToStorage();
        fetchAllocationCalculation();
    });

    clearHouseholdBtn.addEventListener("click", () => {
        localStorage.removeItem(STORAGE_KEY);
        confirmedCashInput.value = "";
        unsettledInput.value = "0";
        otherReservesInput.value = "0";
        emergencyFloorInput.value = "450000";
        hold2330.value = "";
        hold2308.value = "";
        if (hold2383) hold2383.value = "";
        if (hold2454) hold2454.value = "";
        hold0050.value = "";
        hold006208.value = "";
        hold009816.value = "";
        maxSingleEqPct.value = "";
        maxSingleAssetPct.value = "";
        fetchAllocationCalculation();
    });

    resetTranchesBtn.addEventListener("click", async () => {
        try {
            const resp = await fetch("/api/v1/tranches/reset", { method: "POST" });
            const res = await resp.json();
            if (res.ledger) {
                latestLedgerState = res.ledger;
                renderTranchesPanel(res.ledger);
            }
            fetchAllocationCalculation();
        } catch (err) {
            console.error("Reset Tranches Error:", err);
        }
    });

    calcBtn.addEventListener("click", () => fetchAllocationCalculation());
    strategySelect.addEventListener("change", () => fetchAllocationCalculation());
    modeSelect.addEventListener("change", () => fetchAllocationCalculation());

    // ═══════════════════════════════════════════════════════════════════════════
    // 9. V7.0 葛蘭碧八大法則 (Granville's Eight Rules) 暨 台灣/美國/韓國/日本跨市場監控
    // ═══════════════════════════════════════════════════════════════════════════
    let granvilleChartInstance = null;
    let currentGranvilleReqId = 0;
    let currentGranvilleAbortCtrl = null;
    let latestGranvilleSnapshot = null;
    const LOCAL_TX_STORAGE_KEY = "v7_local_tx_history";

    // DOM 參照
    const navViewAllBtn = document.getElementById("navViewAllBtn");
    const navViewGranvilleBtn = document.getElementById("navViewGranvilleBtn");
    const navViewClassicBtn = document.getElementById("navViewClassicBtn");

    const loadUserSnapshotPresetBtn = document.getElementById("loadUserSnapshotPresetBtn");
    const ledgerEventType = document.getElementById("ledgerEventType");
    const ledgerTickerSelect = document.getElementById("ledgerTickerSelect");
    const ledgerSharesInput = document.getElementById("ledgerSharesInput");
    const ledgerAmountInput = document.getElementById("ledgerAmountInput");
    const recordLocalTxBtn = document.getElementById("recordLocalTxBtn");
    const localTxStatusNote = document.getElementById("localTxStatusNote");
    const localTxHistoryBox = document.getElementById("localTxHistoryBox");

    const granvilleMasterSection = document.getElementById("granvilleMasterSection");
    const granvilleStatusBadge = document.getElementById("granvilleStatusBadge");
    const granvilleMaSelect = document.getElementById("granvilleMaSelect");
    const granvilleSlopeKInput = document.getElementById("granvilleSlopeKInput");
    const granvilleFlatThreshInput = document.getElementById("granvilleFlatThreshInput");
    const granvilleConfirmDaysInput = document.getElementById("granvilleConfirmDaysInput");
    const granvilleAtrMultInput = document.getElementById("granvilleAtrMultInput");
    const toggleRuleMarkersChk = document.getElementById("toggleRuleMarkersChk");
    const runGranvilleBtn = document.getElementById("runGranvilleBtn");

    const granvilleChartTitle = document.getElementById("granvilleChartTitle");
    const granvilleChartCanvas = document.getElementById("granvilleChartCanvas");
    const selectedSignalInspector = document.getElementById("selectedSignalInspector");
    const granvilleMaBiasBox = document.getElementById("granvilleMaBiasBox");
    const granvilleEightRulesGrid = document.getElementById("granvilleEightRulesGrid");
    const granvilleBreakoutBox = document.getElementById("granvilleBreakoutBox");
    const granvilleTradeRiskBox = document.getElementById("granvilleTradeRiskBox");
    const granvilleHistoricalSignalsBox = document.getElementById("granvilleHistoricalSignalsBox");
    const granvilleBacktestBox = document.getElementById("granvilleBacktestBox");

    const globalMarketsSection = document.getElementById("globalMarketsSection");
    const globalSyncBadge = document.getElementById("globalSyncBadge");
    const globalMarketsContentBox = document.getElementById("globalMarketsContentBox");

    // ── 9.1 視圖模式切換 (簡易白話 / 葛蘭碧專業 / 經典V6 / 完整展開) ──
    const navViewSimpleBtn = document.getElementById("navViewSimpleBtn");
    const simpleDigestSection = document.getElementById("simpleDigestSection");
    const simpleVerdictBanner = document.getElementById("simpleVerdictBanner");
    const simpleTrafficLight = document.getElementById("simpleTrafficLight");
    const simpleDigestHeading = document.getElementById("simpleDigestHeading");
    const simpleVerdictReason = document.getElementById("simpleVerdictReason");
    const simpleTrendHeadline = document.getElementById("simpleTrendHeadline");
    const simpleTrendDesc = document.getElementById("simpleTrendDesc");
    const simpleMiniPrices = document.getElementById("simpleMiniPrices");
    const simpleSafetyHeadline = document.getElementById("simpleSafetyHeadline");
    const simpleSafetyDesc = document.getElementById("simpleSafetyDesc");
    const simpleActionHeadline = document.getElementById("simpleActionHeadline");
    const simpleActionList = document.getElementById("simpleActionList");
    const simpleLoadPresetBtn = document.getElementById("simpleLoadPresetBtn");
    const simpleJumpCashBtn = document.getElementById("simpleJumpCashBtn");
    const jumpToProViewBtn = document.getElementById("jumpToProViewBtn");

    let latestTradePlanForSimple = null;
    let latestGlobalSummaryForSimple = "台美韓日市場同步中...";

    function switchDashboardViewMode(mode) {
        const allButtons = [navViewSimpleBtn, navViewAllBtn, navViewGranvilleBtn, navViewClassicBtn];
        allButtons.forEach((btn) => {
            if (btn) btn.classList.remove("active-view-tab");
        });
        if (mode === "simple" && navViewSimpleBtn) navViewSimpleBtn.classList.add("active-view-tab");
        else if (mode === "granville" && navViewGranvilleBtn) navViewGranvilleBtn.classList.add("active-view-tab");
        else if (mode === "classic" && navViewClassicBtn) navViewClassicBtn.classList.add("active-view-tab");
        else if (navViewAllBtn) navViewAllBtn.classList.add("active-view-tab");

        const isSimple = mode === "simple";

        // Provenance bar & heavy panels
        const provBar = document.getElementById("globalProvenanceBar");
        if (provBar) provBar.classList.toggle("hidden-by-view-mode", isSimple);

        const hhPanel = document.querySelector(".household-panel");
        if (hhPanel) hhPanel.classList.toggle("hidden-by-view-mode", isSimple);

        const classicOnlySelectors = [
            ".metrics-section",
            ".metrics-row",
            ".sentiment-panel",
            ".main-content-row",
            ".allocation-panel",
            ".exposure-panel",
            ".backtest-panel",
            ".info-panel",
        ];
        classicOnlySelectors.forEach((sel) => {
            document.querySelectorAll(sel).forEach((el) => {
                const hideInGranville = (mode === "granville") && ![".allocation-panel", ".exposure-panel"].includes(sel);
                el.classList.toggle("hidden-by-view-mode", isSimple || hideInGranville);
            });
        });

        if (simpleDigestSection) {
            simpleDigestSection.classList.toggle("hidden-by-view-mode", mode === "classic");
        }

        if (granvilleMasterSection) {
            granvilleMasterSection.classList.toggle("hidden-by-view-mode", mode === "classic");
            granvilleMasterSection.classList.toggle("simple-mode-compact", isSimple);
        }
        if (globalMarketsSection) {
            globalMarketsSection.classList.toggle("hidden-by-view-mode", isSimple || mode === "classic");
        }
        const v8Sec = document.getElementById("v8QuantSection");
        if (v8Sec) {
            v8Sec.classList.toggle("hidden-by-view-mode", isSimple || mode === "classic");
        }
    }

    function updateSimpleDigestPanel() {
        if (!simpleDigestSection) return;
        const snap = latestGranvilleSnapshot;
        const tp = latestTradePlanForSimple;
        if (!snap || !snap.granville) return;

        const g = snap.granville;
        const code = snap.code || "";
        const name = snap.name || "";
        const maSys = g.ma_systems || {};
        const ma20 = maSys.MA20 || {};
        const ma200 = maSys.MA200 || {};
        const price = g.latest_price;

        // 1. 步驟 1：走勢白話翻譯
        const ma200Dir = ma200.slope_info ? ma200.slope_info.direction : "";
        const ma20Bias = ma20.bias_pct;
        const ma200Bias = ma200.bias_pct;
        const above200 = (ma200.ma_value && price >= ma200.ma_value);
        const above20 = (ma20.ma_value && price >= ma20.ma_value);

        let trendTitle = "盤整觀察中";
        let trendDescParts = [];
        if (ma200.ma_value) {
            if (above200 && ma200Dir === "RISING") {
                trendTitle = above20 ? "長短線皆偏多（站穩月線與年線）" : "長線偏多，但短線拉回整理";
                trendDescParts.push("長期年線 (200日) 向上，代表大方向仍偏向多頭。");
            } else if (!above200) {
                trendTitle = "股價低於年線（中長線偏弱整理）";
                trendDescParts.push("目前股價位於 200 日平均成本線下方，上方套牢賣壓較重，切勿急著抄底。");
            } else {
                trendTitle = "股價位於年線附近震盪";
                trendDescParts.push("目前股價在長期均線附近整理，等待明確方向。");
            }
        } else {
            trendTitle = above20 ? "短線站上月線（上市天數尚不足年線）" : "短線低於月線（整理中）";
            trendDescParts.push("此標的掛牌交易日尚不足 200 天，改以短期 20 日月線觀察走勢。");
        }

        if (ma20Bias !== null && ma20Bias !== undefined) {
            if (ma20Bias >= 8) {
                trendDescParts.push(`短期已高於月線 +${formatNumber(ma20Bias, 1)}%，漲幅偏快，小心過熱拉回。`);
            } else if (ma20Bias <= -6) {
                trendDescParts.push(`短期低於月線 ${formatNumber(ma20Bias, 1)}%，短線跌深但尚未確認止跌。`);
            } else {
                trendDescParts.push(`目前距離月線 ${ma20Bias > 0 ? "+" : ""}${formatNumber(ma20Bias, 1)}%，波動在正常範圍內。`);
            }
        }

        if (simpleTrendHeadline) simpleTrendHeadline.textContent = trendTitle;
        if (simpleTrendDesc) simpleTrendDesc.textContent = trendDescParts.join(" ");
        if (simpleMiniPrices) {
            simpleMiniPrices.innerHTML = `
                <span>最新收盤價 <strong>$${formatNumber(price, 2)}</strong></span>
                <span>月線(20日) <strong>${ma20.ma_value ? "$" + formatNumber(ma20.ma_value, 1) : "資料不足"}</strong></span>
                <span>年線(200日) <strong>${ma200.ma_value ? "$" + formatNumber(ma200.ma_value, 1) : "資料不足"}</strong></span>
            `;
        }

        // 2. 步驟 2：家庭 45 萬預備金安全檢查
        let safetyOk = false;
        let safetyTitle = "🔒 尚未填寫家庭現金";
        let safetyDesc = "請點下方「一鍵載入參考持股與現金」或手動填寫可動用現金，系統確認留足 45 萬元底線後才會計算可買預算。";
        if (tp && tp.portfolio_risk_engine) {
            const pre = tp.portfolio_risk_engine;
            const gate = pre.household_gate || {};
            const tsmc = pre.tsmc_2330_direct_and_indirect;
            if (gate.is_approved_for_action) {
                safetyOk = true;
                safetyTitle = `✅ 安全過關（本批上限 $${formatIntTwd(gate.max_allowable_outlay_twd)}）`;
                safetyDesc = `已確認扣款後仍守住 45 萬元家庭緊急預備金底線。` +
                    (tsmc ? `（提醒：加計 ETF 後，您目前對台積電總曝險約占股票組合 ${formatNumber(tsmc.pct_of_equity_portfolio, 1)}%）` : "");
            } else if (gate.gate_status === "BLOCKED_BY_CASH_FLOOR") {
                safetyTitle = "🛑 預備金不足，強制暫停買進";
                safetyDesc = "目前可動用現金扣除買進後會低於 45 萬元家庭安全底線，系統強制將本次可執行預算設為 0 元。";
            }
        }
        if (simpleSafetyHeadline) simpleSafetyHeadline.textContent = safetyTitle;
        if (simpleSafetyDesc) simpleSafetyDesc.textContent = safetyDesc;

        // 3. 步驟 3：白話行動建議 + 頂部紅黃綠燈總結論
        const confirmedIds = (g.active_confirmed_signals || []).map((s) => s.rule_id);
        const hasBuyB1B3 = confirmedIds.some((r) => ["B1", "B2", "B3"].includes(r));
        const hasBuyB4 = confirmedIds.includes("B4");
        const hasSellS1S3 = confirmedIds.some((r) => ["S1", "S2", "S3"].includes(r));
        const hasSellS4 = confirmedIds.includes("S4");
        const isEtf = snap.asset_type === "etf" || ["0050", "006208", "009816"].includes(code);

        let light = "🟡";
        let bannerMod = "";
        let verdictTitle = `${code} ${name}：目前先觀望，不用急著動作`;
        let verdictSub = "目前沒有出現需要馬上買進或賣出的確認訊號，維持原本的長期持有與定期定額紀律即可。";
        let actionHeadline = "⏸️ 觀望等待，維持原定紀律";

        if (hasBuyB1B3 && safetyOk) {
            light = "🟢";
            bannerMod = "verdict-green";
            verdictTitle = `${code} ${name}：出現順勢買進機會，且家庭安全底線已過關`;
            verdictSub = `技術面出現已確認之買進法則 (${confirmedIds.join(", ")})，且家庭 45 萬緊急預備金充足，可列入本批評估加碼名單。`;
            actionHeadline = "✅ 可依分批預算評估分次進場";
        } else if (hasBuyB1B3 && !safetyOk) {
            light = "🟡";
            verdictTitle = `${code} ${name}：雖有技術買點，但家庭現金尚未過關（暫緩買進）`;
            verdictSub = "請先確認可動用現金是否高於 45 萬元緊急預備金底線；未通過前不建議動用資金。";
            actionHeadline = "🔒 先確認家庭現金底線再評估";
        } else if (hasSellS1S3) {
            light = "🔴";
            bannerMod = "verdict-red";
            verdictTitle = isEtf
                ? `${code} ${name}：短線轉弱，建議暫停加碼追價（長線核心 ETF 不必恐慌全賣）`
                : `${code} ${name}：均線轉弱警示，暫停加碼並檢視持股比例`;
            verdictSub = isEtf
                ? `出現技術轉弱訊號 (${confirmedIds.join(", ")})，市值型 ETF 適合長期持有，建議先暫停額外單筆加碼即可。`
                : `出現技術轉弱訊號 (${confirmedIds.join(", ")})，請檢視下方參考防守價與單一持股集中度。`;
            actionHeadline = isEtf ? "🛡️ 暫停單筆加碼，長線 ETF 續抱" : "⚠️ 暫停加碼，注意風險與減碼評估";
        } else if (hasSellS4) {
            light = "🟡";
            verdictTitle = `${code} ${name}：短期漲多過熱，切勿追高`;
            verdictSub = "股價偏離均線過遠（S4 過熱警訊），長期趨勢雖未反轉，但不建議在此追價，可評估是否部分獲利了結。";
            actionHeadline = "🌡️ 不追高，可評估小幅獲利了結";
        } else if (hasBuyB4) {
            light = "🟡";
            verdictTitle = `${code} ${name}：跌深出現反彈訊號（逆勢高風險，保守者先觀望）`;
            verdictSub = "B4 屬於下降趨勢中的短線搶反彈訊號，長期方向尚未翻多，穩健型長線投資人建議繼續等待。";
            actionHeadline = "⚠️ 逆勢反彈風險高，長線建議續觀望";
        }

        if (simpleTrafficLight) simpleTrafficLight.textContent = light;
        if (simpleVerdictBanner) {
            simpleVerdictBanner.className = `simple-verdict-banner ${bannerMod}`;
        }
        if (simpleDigestHeading) simpleDigestHeading.textContent = verdictTitle;
        if (simpleVerdictReason) simpleVerdictReason.textContent = verdictSub;
        if (simpleActionHeadline) simpleActionHeadline.textContent = actionHeadline;

        const stopPrice = tp && tp.primary_stop_loss ? tp.primary_stop_loss.stop_price : null;
        const stopPct = tp && tp.primary_stop_loss ? tp.primary_stop_loss.risk_pct : null;
        const stopLine = stopPrice
            ? `🛡️ 參考防守價（停損線）：約 $${formatNumber(stopPrice, 2)}（距現價約 -${formatNumber(stopPct, 1)}%），跌破代表短期轉弱。`
            : "🛡️ 參考防守價：等待完整報價後自動顯示。";

        if (simpleActionList) {
            simpleActionList.innerHTML = `
                <li>${escapeHtml(stopLine)}</li>
                <li>🌏 海外市場風向（台美韓日）：${escapeHtml(latestGlobalSummaryForSimple)}</li>
                <li>📌 本工具為研究與風控輔助，絕不會自動幫您下單。</li>
            `;
        }
    }

    if (navViewSimpleBtn) navViewSimpleBtn.addEventListener("click", () => switchDashboardViewMode("simple"));
    if (navViewAllBtn) navViewAllBtn.addEventListener("click", () => switchDashboardViewMode("all"));
    if (navViewGranvilleBtn) navViewGranvilleBtn.addEventListener("click", () => switchDashboardViewMode("granville"));
    if (navViewClassicBtn) navViewClassicBtn.addEventListener("click", () => switchDashboardViewMode("classic"));

    if (jumpToProViewBtn) {
        jumpToProViewBtn.addEventListener("click", () => switchDashboardViewMode("all"));
    }
    if (simpleLoadPresetBtn) {
        simpleLoadPresetBtn.addEventListener("click", () => {
            if (loadUserSnapshotPresetBtn) loadUserSnapshotPresetBtn.click();
        });
    }
    if (simpleJumpCashBtn) {
        simpleJumpCashBtn.addEventListener("click", () => {
            const hhPanel = document.querySelector(".household-panel");
            if (hhPanel) {
                hhPanel.classList.remove("hidden-by-view-mode");
                const detailsEl = hhPanel.querySelector(".private-holdings-details");
                if (detailsEl) detailsEl.open = true;
                hhPanel.scrollIntoView({ behavior: "smooth", block: "start" });
            }
        });
    }

    // ── 9.2 本機持股快照基準載入與現金/股息/買賣異動快記 ──
    function renderLocalTxHistory() {
        if (!localTxHistoryBox) return;
        try {
            const raw = localStorage.getItem(LOCAL_TX_STORAGE_KEY);
            const list = raw ? JSON.parse(raw) : [];
            if (!Array.isArray(list) || list.length === 0) {
                localTxHistoryBox.textContent = "尚無本機異動紀錄（可於上方記錄股息入帳、現金增減或持股買賣）。";
                return;
            }
            const recent = list.slice(-5).reverse();
            localTxHistoryBox.innerHTML = recent.map((item) => (
                `<div style="padding:3px 0; border-bottom:1px solid rgba(255,255,255,0.06);">` +
                `<span>[${escapeHtml(item.timestamp)}]</span> ` +
                `<strong>${escapeHtml(item.label)}</strong>｜${escapeHtml(item.detail)}` +
                `</div>`
            )).join("");
        } catch (err) {
            localTxHistoryBox.textContent = "";
        }
    }

    if (loadUserSnapshotPresetBtn) {
        loadUserSnapshotPresetBtn.addEventListener("click", () => {
            hold2330.value = "120";
            hold2308.value = "30";
            if (hold2383) hold2383.value = "10";
            if (hold2454) hold2454.value = "15";
            hold0050.value = "1200";
            hold006208.value = "150";
            hold009816.value = "19000";
            emergencyFloorInput.value = "450000";
            unsettledInput.value = "0";
            otherReservesInput.value = "0";

            // 依快照股票水位約 44.24% 與即時觀察清單市值動態推算參考現金（取整至千元，不硬編碼敏感數值）
            let eqVal = 0;
            const snapShares = { "2330": 120, "2308": 30, "2383": 10, "2454": 15, "0050": 1200, "006208": 150, "009816": 19000 };
            (watchlistCache || []).forEach((w) => {
                const sh = snapShares[w.code] || 0;
                if (sh > 0 && Number.isFinite(Number(w.current_price))) {
                    eqVal += Math.floor(sh * Number(w.current_price));
                }
            });
            const impliedCash = eqVal > 0 ? Math.round((eqVal * (1 - 0.4424) / 0.4424) / 1000) * 1000 : 600000;
            confirmedCashInput.value = String(impliedCash);

            savePrivateConfigToStorage();
            if (localTxStatusNote) {
                localTxStatusNote.textContent = "✅ 已載入歷史持股快照基準 (2330:120, 2308:30, 2383:10, 2454:15, 0050:1200, 006208:150, 009816:19000) 並重算風控！";
                localTxStatusNote.style.color = "#34d399";
            }
            fetchAllocationCalculation();
            if (typeof updateSimpleHoldingsPnlStrip === "function") {
                updateSimpleHoldingsPnlStrip();
            }
            if (isCurrentTickerValid) {
                fetchGranvilleRiskCheck(activeTicker);
                if (typeof fetchV8RiskAudit === "function") {
                    fetchV8RiskAudit(activeTicker);
                }
            }
        });
    }

    if (recordLocalTxBtn) {
        recordLocalTxBtn.addEventListener("click", () => {
            const evType = ledgerEventType ? ledgerEventType.value : "DIVIDEND";
            const tCode = ledgerTickerSelect ? ledgerTickerSelect.value : "2330";
            const shDelta = Math.max(0, Math.floor(Number(ledgerSharesInput ? ledgerSharesInput.value : 0) || 0));
            const amtDelta = Math.max(0, Math.round(Number(ledgerAmountInput ? ledgerAmountInput.value : 0) || 0));

            let curCash = Number(confirmedCashInput.value) || 0;
            const holdInputMap = {
                "2330": hold2330,
                "0050": hold0050,
                "006208": hold006208,
                "009816": hold009816,
                "2308": hold2308,
                "2383": hold2383,
                "2454": hold2454,
            };
            const targetHoldInput = holdInputMap[tCode];
            let curShares = targetHoldInput ? (Math.floor(Number(targetHoldInput.value) || 0)) : 0;

            let label = "";
            let detail = "";
            if (evType === "DIVIDEND") {
                curCash += amtDelta;
                label = `💰 領取 ${tCode} 股息`;
                detail = `現金 +$${formatIntTwd(amtDelta)} -> $${formatIntTwd(curCash)}`;
            } else if (evType === "CASH_DEPOSIT") {
                curCash += amtDelta;
                label = "🏦 新增存入現金";
                detail = `現金 +$${formatIntTwd(amtDelta)} -> $${formatIntTwd(curCash)}`;
            } else if (evType === "CASH_WITHDRAW") {
                curCash = Math.max(0, curCash - amtDelta);
                label = "📤 提領現金支出";
                detail = `現金 -$${formatIntTwd(amtDelta)} -> $${formatIntTwd(curCash)}`;
            } else if (evType === "BUY_SHARES") {
                curShares += shDelta;
                curCash = Math.max(0, curCash - amtDelta);
                if (targetHoldInput) targetHoldInput.value = String(curShares);
                label = `📈 買進 ${tCode}`;
                detail = `股數 +${shDelta} (現有 ${curShares} 股)，現金 -$${formatIntTwd(amtDelta)}`;
            } else if (evType === "SELL_SHARES") {
                curShares = Math.max(0, curShares - shDelta);
                curCash += amtDelta;
                if (targetHoldInput) targetHoldInput.value = String(curShares);
                label = `📉 賣出 ${tCode}`;
                detail = `股數 -${shDelta} (現有 ${curShares} 股)，現金 +$${formatIntTwd(amtDelta)}`;
            }

            confirmedCashInput.value = String(curCash);
            savePrivateConfigToStorage();

            try {
                const raw = localStorage.getItem(LOCAL_TX_STORAGE_KEY);
                const list = raw ? JSON.parse(raw) : [];
                list.push({
                    timestamp: new Date().toISOString().slice(0, 16).replace("T", " "),
                    event_type: evType,
                    ticker: tCode,
                    shares_delta: shDelta,
                    amount_twd: amtDelta,
                    label,
                    detail,
                });
                localStorage.setItem(LOCAL_TX_STORAGE_KEY, JSON.stringify(list.slice(-30)));
            } catch (err) {
                console.warn("無法記錄本機交易歷史:", err);
            }

            renderLocalTxHistory();
            fetchAllocationCalculation();
            if (isCurrentTickerValid) {
                fetchGranvilleRiskCheck(activeTicker);
            }
        });
    }

    // ── 9.3 當標的無效時清除葛蘭碧狀態 ──
    function invalidateGranvilleState(badTicker, errorMsg) {
        currentGranvilleReqId += 1;
        if (currentGranvilleAbortCtrl) {
            currentGranvilleAbortCtrl.abort();
        }
        if (granvilleStatusBadge) {
            granvilleStatusBadge.textContent = "⛔ 查無行情";
        }
        if (simpleTrafficLight) simpleTrafficLight.textContent = "⛔";
        if (simpleVerdictBanner) simpleVerdictBanner.className = "simple-verdict-banner verdict-red";
        if (simpleDigestHeading) simpleDigestHeading.textContent = `查無標的 ${badTicker}，已暫停評估`;
        if (simpleVerdictReason) simpleVerdictReason.textContent = errorMsg || "請確認股票代碼是否正確，或直接點選上方五大熱門標的。";
        if (granvilleChartInstance) {
            granvilleChartInstance.destroy();
            granvilleChartInstance = null;
        }
        const msgHtml = `<div class="error-banner-box">⛔ <strong>無法執行葛蘭碧八法則分析 (${escapeHtml(badTicker)})：</strong>${escapeHtml(errorMsg)}</div>`;
        if (granvilleMaBiasBox) granvilleMaBiasBox.innerHTML = msgHtml;
        if (granvilleEightRulesGrid) granvilleEightRulesGrid.innerHTML = msgHtml;
        if (granvilleBreakoutBox) granvilleBreakoutBox.innerHTML = msgHtml;
        if (granvilleTradeRiskBox) granvilleTradeRiskBox.innerHTML = msgHtml;
        if (granvilleHistoricalSignalsBox) granvilleHistoricalSignalsBox.innerHTML = msgHtml;
        if (granvilleBacktestBox) granvilleBacktestBox.innerHTML = msgHtml;
    }

    function getGranvilleControlParams() {
        const maWindow = parseInt(granvilleMaSelect ? granvilleMaSelect.value : "200", 10) || 200;
        const slopeK = Math.max(1, Math.min(30, parseInt(granvilleSlopeKInput ? granvilleSlopeKInput.value : "5", 10) || 5));
        const flatThresh = Math.max(0.01, Math.min(5.0, parseFloat(granvilleFlatThreshInput ? granvilleFlatThreshInput.value : "0.15") || 0.15));
        const confirmDays = Math.max(1, Math.min(10, parseInt(granvilleConfirmDaysInput ? granvilleConfirmDaysInput.value : "3", 10) || 3));
        const atrMult = Math.max(0.5, Math.min(10.0, parseFloat(granvilleAtrMultInput ? granvilleAtrMultInput.value : "2.0") || 2.0));
        return { maWindow, slopeK, flatThresh, confirmDays, atrMult };
    }

    // ── 9.4 載入葛蘭碧八大法則完整分析套件 ──
    async function fetchGranvilleSuite(ticker, forceRefresh = false) {
        if (!granvilleMasterSection) return;
        const reqId = ++currentGranvilleReqId;
        if (currentGranvilleAbortCtrl) {
            currentGranvilleAbortCtrl.abort();
        }
        currentGranvilleAbortCtrl = new AbortController();

        const p = getGranvilleControlParams();
        if (granvilleStatusBadge) {
            granvilleStatusBadge.textContent = `${ticker}｜MA${p.maWindow} 運算中...`;
        }

        try {
            const qs = new URLSearchParams({
                ma_window: String(p.maWindow),
                slope_lookback_k: String(p.slopeK),
                slope_flat_threshold_pct: String(p.flatThresh),
                breakout_confirm_days: String(p.confirmDays),
                atr_stop_mult: String(p.atrMult),
                force_refresh: forceRefresh ? "true" : "false",
            });
            const resp = await fetch(`/api/v1/granville/${encodeURIComponent(ticker)}?${qs.toString()}`, {
                signal: currentGranvilleAbortCtrl.signal,
            });
            const result = await resp.json();
            if (reqId !== currentGranvilleReqId) return;

            if (!resp.ok || !result.success || !result.granville) {
                invalidateGranvilleState(ticker, result.message || "無法取得葛蘭碧分析資料");
                return;
            }

            latestGranvilleSnapshot = result;
            const g = result.granville;
            const confirmedList = (g.active_confirmed_signals || []).map((s) => s.rule_id);
            if (granvilleStatusBadge) {
                granvilleStatusBadge.textContent = confirmedList.length > 0
                    ? `${result.code} ${result.name}｜MA${p.maWindow} 已確認：${confirmedList.join(", ")}`
                    : `${result.code} ${result.name}｜MA${p.maWindow} 觀望/待確認 (${g.as_of_date})`;
            }

            renderGranvilleChart(result.code, result.name, g);
            renderGranvilleMaBiasTable(g);
            renderGranvilleEightRulesGrid(g);
            renderGranvilleBreakoutBox(g.breakout_validation);
            renderGranvilleHistoricalSignals(g.historical_signals || []);
            if (result.trade_plan) {
                renderGranvilleTradeRiskBox(result.trade_plan);
            }

            // 同步執行結合個人持股與 45萬緊急預備金底線之 POST /api/v1/granville/risk-check
            fetchGranvilleRiskCheck(ticker);
            // 同步執行逐條歷史回測與 MA20/60/120/200 樣本外驗證
            fetchGranvilleBacktestReport(ticker, p.maWindow, forceRefresh);
        } catch (err) {
            if (err.name === "AbortError") return;
            if (reqId !== currentGranvilleReqId) return;
            invalidateGranvilleState(ticker, err.message || "網路異常");
        }
    }

    // ── 9.5 渲染日 K 線 (High/Low/Close) + MA20/60/120/200 疊加與八大法則標記圖 ──
    function renderGranvilleChart(code, name, g) {
        if (!granvilleChartCanvas) return;
        const series = g.chart_series || [];
        const histSignals = g.historical_signals || [];
        const showMarkers = toggleRuleMarkersChk ? toggleRuleMarkersChk.checked : true;

        if (granvilleChartTitle) {
            granvilleChartTitle.textContent = `📊 ${code} ${name} 日 K 高低收盤區間與 MA20 / MA60 / MA120 / MA200 疊加圖 (主判斷均線: MA${g.primary_ma_window})`;
        }

        const labels = series.map((r) => r.date);
        const closes = series.map((r) => r.close);
        const highs = series.map((r) => r.high);
        const lows = series.map((r) => r.low);
        const ma20s = series.map((r) => r.ma20);
        const ma60s = series.map((r) => r.ma60);
        const ma120s = series.map((r) => r.ma120);
        const ma200s = series.map((r) => r.ma200);

        // 對齊歷史訊號在圖表上的確認日座標點
        const dateToIdx = {};
        labels.forEach((d, idx) => { dateToIdx[d] = idx; });

        const buyMarkerData = new Array(labels.length).fill(null);
        const sellMarkerData = new Array(labels.length).fill(null);
        const signalByChartIdx = {};

        if (showMarkers) {
            histSignals.forEach((sig) => {
                const targetDate = sig.confirm_date || sig.trigger_date;
                const idx = dateToIdx[targetDate];
                if (idx !== undefined) {
                    signalByChartIdx[idx] = sig;
                    if (String(sig.rule_id).startsWith("B")) {
                        buyMarkerData[idx] = closes[idx];
                    } else {
                        sellMarkerData[idx] = closes[idx];
                    }
                }
            });
        }

        const ctx = granvilleChartCanvas.getContext("2d");
        if (granvilleChartInstance) {
            granvilleChartInstance.destroy();
        }

        granvilleChartInstance = new Chart(ctx, {
            type: "line",
            data: {
                labels,
                datasets: [
                    {
                        label: "收盤價 (Close)",
                        data: closes,
                        borderColor: "#f8fafc",
                        borderWidth: 2,
                        pointRadius: 0,
                        tension: 0.1,
                        order: 2,
                    },
                    {
                        label: "日內高點 (High)",
                        data: highs,
                        borderColor: "rgba(148, 163, 184, 0.25)",
                        borderWidth: 1,
                        pointRadius: 0,
                        fill: "+1",
                        backgroundColor: "rgba(148, 163, 184, 0.07)",
                        order: 6,
                    },
                    {
                        label: "日內低點 (Low)",
                        data: lows,
                        borderColor: "rgba(148, 163, 184, 0.25)",
                        borderWidth: 1,
                        pointRadius: 0,
                        fill: false,
                        order: 6,
                    },
                    {
                        label: "MA20 (短期月線)",
                        data: ma20s,
                        borderColor: "#38bdf8",
                        borderWidth: g.primary_ma_window === 20 ? 2.5 : 1.3,
                        pointRadius: 0,
                        fill: false,
                        order: 3,
                    },
                    {
                        label: "MA60 (中期季線)",
                        data: ma60s,
                        borderColor: "#f59e0b",
                        borderWidth: g.primary_ma_window === 60 ? 2.5 : 1.3,
                        pointRadius: 0,
                        fill: false,
                        order: 3,
                    },
                    {
                        label: "MA120 (半年線)",
                        data: ma120s,
                        borderColor: "#a855f7",
                        borderWidth: g.primary_ma_window === 120 ? 2.5 : 1.3,
                        pointRadius: 0,
                        fill: false,
                        order: 4,
                    },
                    {
                        label: "MA200 (長期年線)",
                        data: ma200s,
                        borderColor: "#ec4899",
                        borderWidth: g.primary_ma_window === 200 ? 2.6 : 1.5,
                        pointRadius: 0,
                        fill: false,
                        order: 3,
                    },
                    {
                        label: "買進法則確認點 (B1~B4)",
                        data: buyMarkerData,
                        borderColor: "#10b981",
                        backgroundColor: "#10b981",
                        pointStyle: "triangle",
                        pointRadius: 7,
                        pointHoverRadius: 9,
                        showLine: false,
                        order: 1,
                    },
                    {
                        label: "賣出法則確認點 (S1~S4)",
                        data: sellMarkerData,
                        borderColor: "#ef4444",
                        backgroundColor: "#ef4444",
                        pointStyle: "rectRot",
                        pointRadius: 7,
                        pointHoverRadius: 9,
                        showLine: false,
                        order: 1,
                    },
                ],
            },
            options: {
                responsive: true,
                maintainAspectRatio: false,
                interaction: { mode: "index", intersect: false },
                onClick: (evt, elements) => {
                    if (!elements || elements.length === 0) return;
                    const idx = elements[0].index;
                    if (signalByChartIdx[idx]) {
                        inspectHistoricalSignal(signalByChartIdx[idx]);
                    } else if (series[idx]) {
                        const bar = series[idx];
                        selectedSignalInspector.innerHTML = `
                            <strong>📅 交易日 ${escapeHtml(bar.date)} 盤後快照（當日無新確認之八法則訊號）</strong>｜
                            開盤 <code>$${formatNumber(bar.open)}</code>・最高 <code>$${formatNumber(bar.high)}</code>・最低 <code>$${formatNumber(bar.low)}</code>・收盤 <code>$${formatNumber(bar.close)}</code>｜
                            MA20: <code>${formatNumber(bar.ma20)}</code>・MA60: <code>${formatNumber(bar.ma60)}</code>・MA120: <code>${formatNumber(bar.ma120)}</code>・MA200: <code>${formatNumber(bar.ma200)}</code>｜
                            主均線乖離: <code>${formatNumber(bar.bias_primary)}%</code>・ATR14: <code>${formatNumber(bar.atr14)}</code>
                        `;
                    }
                },
                plugins: {
                    legend: {
                        display: true,
                        labels: { color: "#cbd5e1", font: { size: 11 }, boxWidth: 12 },
                    },
                },
                scales: {
                    x: {
                        grid: { color: "rgba(255,255,255,0.04)" },
                        ticks: { color: "#94a3b8", font: { size: 10 }, maxTicksLimit: 10 },
                    },
                    y: {
                        grid: { color: "rgba(255,255,255,0.05)" },
                        ticks: { color: "#94a3b8", font: { size: 10 } },
                    },
                },
            },
        });
    }

    function inspectHistoricalSignal(sig) {
        if (!selectedSignalInspector || !sig) return;
        const dipInfo = sig.dip_metrics
            ? `<br>📌 <strong>假突破/假跌破細節：</strong>穿越日 <code>${escapeHtml(sig.dip_metrics.break_below_date || sig.dip_metrics.break_above_date || sig.trigger_date)}</code>，` +
              `期間最大偏離幅度 <code>${formatNumber(sig.dip_metrics.max_dip_pct ?? sig.dip_metrics.max_pop_pct, 2)}%</code>，` +
              `恢復確認日 <code>${escapeHtml(sig.dip_metrics.recovery_date || sig.dip_metrics.drop_back_date || sig.confirm_date)}</code>，` +
              `歷時 <code>${escapeHtml(sig.dip_metrics.trading_days_below ?? sig.dip_metrics.trading_days_above ?? "--")}</code> 個交易日。`
            : "";
        selectedSignalInspector.innerHTML = `
            <div>
                <span class="rule-code-pill">${escapeHtml(sig.rule_id)} ${escapeHtml(sig.name_zh || "")}</span>
                <strong style="margin-left:6px; color:#f8fafc;">狀態：${escapeHtml(sig.status_zh || sig.status)}</strong>
                <span style="margin-left:10px; color:#93c5fd;">觸發日：<code>${escapeHtml(sig.trigger_date || "--")}</code>｜確認日：<code>${escapeHtml(sig.confirm_date || "待確認")}</code>｜失效日：<code>${escapeHtml(sig.invalidated_date || "無")}</code></span>
            </div>
            <div style="margin-top:6px;">
                💰 觸發價：<code>$${formatNumber(sig.price_at_trigger)}</code>｜確認收盤價：<code>$${formatNumber(sig.price_at_confirm)}</code>｜
                確認日均線：<code>$${formatNumber(sig.ma_at_confirm)}</code>｜確認日乖離率：<code>${formatNumber(sig.bias_at_confirm_pct)}%</code>｜均線斜率：<code>${formatNumber(sig.slope_at_confirm_pct, 3)}%</code>
            </div>
            <div style="margin-top:4px; color:#e2e8f0;">📖 <strong>當時點判定依據（零未來價格回填）：</strong>${escapeHtml(sig.rationale_zh || "")}${dipInfo}</div>
            ${sig.risk_warning_zh ? `<div class="rule-risk-tag" style="margin-top:6px;">⚠️ ${escapeHtml(sig.risk_warning_zh)}</div>` : ""}
        `;
    }

    // ── 9.6 渲染四大均線斜率與雙軌動態乖離率表 (BIAS20/60/120/200 + 252日百分位 + ATR14) ──
    function renderGranvilleMaBiasTable(g) {
        if (!granvilleMaBiasBox) return;
        const maSys = g.ma_systems || {};
        const params = g.strategy_parameters || {};
        const rows = [20, 60, 120, 200].map((w) => {
            const item = maSys[`MA${w}`] || {};
            const sl = item.slope_info || {};
            const pct = item.percentile_252d || {};
            const isPrimary = w === g.primary_ma_window;
            const biasVal = item.bias_pct;
            const biasClass = biasVal > 0 ? "diff-positive" : biasVal < 0 ? "diff-negative" : "";

            let methodAText = "樣本不足";
            if (pct.status === "OK" || pct.status === "PARTIAL_WARMUP_OK") {
                const rankVal = pct.percentile_rank ?? pct.current_percentile_rank;
                const p5Val = pct.p5_threshold_pct ?? pct.p5_threshold;
                const p95Val = pct.p95_threshold_pct ?? pct.p95_threshold;
                const rankStr = rankVal !== null && rankVal !== undefined ? `P${formatNumber(rankVal, 1)}` : "--";
                const extBadge = (pct.is_extreme_positive_p95 || pct.is_extreme_high_95)
                    ? "🔥 高於P95(極端正乖離候選)"
                    : (pct.is_extreme_negative_p5 || pct.is_extreme_low_5)
                        ? "❄️ 低於P5(極端負乖離候選)"
                        : "✅ 常態區間 (P5~P95)";
                methodAText = `當前百分位 <strong>${rankStr}</strong> (P5=${formatNumber(p5Val)}% / P95=${formatNumber(p95Val)}%)｜${extBadge}`;
                if (pct.structural_shift_detected && pct.structural_shift_note_zh) {
                    methodAText += `<br><span style="color:#fbbf24; font-size:11px;">⚠️ ${escapeHtml(pct.structural_shift_note_zh)}</span>`;
                }
            } else if (pct.structural_shift_note_zh || pct.reason_zh) {
                methodAText = `⚠️ 樣本不足（${escapeHtml(pct.structural_shift_note_zh || pct.reason_zh)}）`;
            }

            const atrDist = item.normalized_atr_distance;
            const methodBText = atrDist !== null && atrDist !== undefined
                ? `<strong>${atrDist > 0 ? "+" : ""}${formatNumber(atrDist, 2)} ATR</strong> (${Math.abs(atrDist) >= (params.extreme_atr_mult || 2.5) ? "⚠️ 偏離逾極端倍數" : "常態波動內"})`
                : "樣本不足";

            return `
                <tr style="${isPrimary ? "background:rgba(59,130,246,0.14);" : ""}">
                    <td><strong>${escapeHtml(item.label_zh || `MA${w}`)}</strong> ${isPrimary ? '<span class="badge">主判斷均線</span>' : ""}</td>
                    <td style="text-align:right;">${item.ma_value !== null && item.ma_value !== undefined ? "$" + formatNumber(item.ma_value, 2) : "樣本不足"}</td>
                    <td style="text-align:right;">${sl.slope_pct !== null && sl.slope_pct !== undefined ? (sl.slope_pct > 0 ? "+" : "") + formatNumber(sl.slope_pct, 3) + "%" : "--"}</td>
                    <td>${escapeHtml(sl.direction_zh || sl.direction_label_zh || "樣本不足")}</td>
                    <td style="text-align:right;" class="${biasClass}">${biasVal !== null && biasVal !== undefined ? (biasVal > 0 ? "+" : "") + formatNumber(biasVal, 2) + "%" : "樣本不足"}</td>
                    <td>${methodAText}</td>
                    <td>${methodBText}</td>
                </tr>
            `;
        }).join("");

        granvilleMaBiasBox.innerHTML = `
            <div class="exposure-summary-bar" style="margin-bottom:8px;">
                <span>📐 斜率公式：<code>${escapeHtml(params.slope_formula || "Slope(N,k) = (MA_N(t)/MA_N(t-k) - 1)*100%")}</code> (k=${escapeHtml(params.slope_lookback_k || 5)}日，走平容許區間 ±${escapeHtml(params.slope_flat_threshold_pct || 0.15)}%)</span>
                <span>📏 最新 ATR(14)：<strong>$${formatNumber(g.latest_atr14, 2)}</strong>｜最新收盤價：<strong>$${formatNumber(g.latest_price, 2)}</strong></span>
            </div>
            <table class="audit-table">
                <thead>
                    <tr>
                        <th>均線週期</th>
                        <th style="text-align:right;">均線位置</th>
                        <th style="text-align:right;">斜率 Slope(N,k)</th>
                        <th>趨勢方向判定</th>
                        <th style="text-align:right;">乖離率 BIAS_N</th>
                        <th>方法 A：過去 252 日歷史百分位數動態門檻 (P5 / P95)</th>
                        <th>方法 B：ATR14 標準化乖離距離</th>
                    </tr>
                </thead>
                <tbody>${rows}</tbody>
            </table>
            <div class="methodology-subnote" style="padding:8px 10px;">
                💡 <strong>策略參數聲明：</strong>${escapeHtml(g.ma200_suitability_disclaimer_zh || "")}
            </div>
        `;
    }

    // ── 9.7 渲染八大法則 (B1~B4 / S1~S4) 狀態卡片 ──
    function renderGranvilleEightRulesGrid(g) {
        if (!granvilleEightRulesGrid) return;
        const rulesState = g.rules_state || {};
        const order = ["B1", "B2", "B3", "B4", "S1", "S2", "S3", "S4"];
        granvilleEightRulesGrid.innerHTML = "";

        order.forEach((rid) => {
            const r = rulesState[rid];
            if (!r) return;
            const st = r.status || "UNTRIGGERED";
            let cardClass = "rule-card";
            if (st === "CONFIRMED") {
                cardClass += rid.startsWith("B") ? " state-confirmed-buy" : " state-confirmed-sell";
            } else if (st === "CANDIDATE" || st === "PENDING_CONFIRMATION") {
                cardClass += " state-candidate";
            } else if (st === "INVALIDATED") {
                cardClass += " state-invalidated";
            }

            const card = document.createElement("div");
            card.className = cardClass;
            card.innerHTML = `
                <div class="rule-card-head">
                    <span class="rule-code-pill">${escapeHtml(r.rule_id)}｜${escapeHtml(r.name_zh)}</span>
                    <span class="rule-state-badge">${escapeHtml(r.status_zh || st)}</span>
                </div>
                <div class="rule-dates-row">
                    <span>觸發日: <strong>${escapeHtml(r.trigger_date || "--")}</strong></span>
                    <span>確認日: <strong>${escapeHtml(r.confirm_date || "--")}</strong></span>
                    <span>失效日: <strong>${escapeHtml(r.invalidated_date || "--")}</strong></span>
                </div>
                <div class="rule-rationale">${escapeHtml(r.rationale_zh || r.definition_zh || "")}</div>
                ${r.risk_warning_zh ? `<div class="rule-risk-tag">⚠️ ${escapeHtml(r.risk_warning_zh)}</div>` : ""}
            `;

            if (r.trigger_date) {
                const inspectBtn = document.createElement("button");
                inspectBtn.type = "button";
                inspectBtn.className = "mini-btn touch-target";
                inspectBtn.style.marginTop = "4px";
                inspectBtn.textContent = `🔍 在檢視器查看 ${r.rule_id} 判定細節`;
                inspectBtn.addEventListener("click", () => {
                    const matched = (g.historical_signals || []).filter((h) => h.rule_id === rid);
                    if (matched.length > 0) {
                        inspectHistoricalSignal(matched[matched.length - 1]);
                    } else {
                        inspectHistoricalSignal({
                            rule_id: r.rule_id,
                            name_zh: r.name_zh,
                            status: r.status,
                            status_zh: r.status_zh,
                            trigger_date: r.trigger_date,
                            confirm_date: r.confirm_date,
                            invalidated_date: r.invalidated_date,
                            rationale_zh: r.rationale_zh,
                            risk_warning_zh: r.risk_warning_zh,
                        });
                    }
                });
                card.appendChild(inspectBtn);
            }

            granvilleEightRulesGrid.appendChild(card);
        });
    }

    // ── 9.8 渲染獨立真假突破分析模組 (Breakout Validation) ──
    function renderGranvilleBreakoutBox(bv) {
        if (!granvilleBreakoutBox || !bv) return;
        const latest = bv.latest_breakout || bv.latest_event;
        const sumObj = bv.summary || {};
        const recentList = (bv.events || bv.recent_events || []).slice(-12).reverse();

        const rows = recentList.map((ev) => {
            const f3 = ev.persistence_3d || (ev.persistence_tracking ? ev.persistence_tracking["3d"] : null);
            const f5 = ev.persistence_5d || (ev.persistence_tracking ? ev.persistence_tracking["5d"] : null);
            const f10 = ev.persistence_10d || (ev.persistence_tracking ? ev.persistence_tracking["10d"] : null);
            const fmtTrack = (tObj) => {
                if (!tObj || tObj.status === "PENDING_FUTURE_BARS") return "⏳ 交易日尚未走完(不預測未來)";
                return tObj.held_direction ? "✅ 持續站穩" : (tObj.held_at_horizon_end ? "🟡 期末站回" : "❌ 跌回/穿越");
            };
            const brkMag = ev.breakout_pct ?? ev.breakout_magnitude_pct;
            const slpVal = ev.ma_slope_pct ?? ev.slope_at_breakout_pct;
            const volRatio = ev.volume_ratio;
            const volNote = volRatio !== null && volRatio !== undefined
                ? `量比 ${formatNumber(volRatio, 2)}x (${ev.volume_expanded_auxiliary ? "量增輔助" : "常態量能"})`
                : "--";
            return `
                <tr>
                    <td><strong>${escapeHtml(ev.breakout_date)}</strong></td>
                    <td>${String(ev.direction).includes("UP") ? "📈 向上突破" : "📉 向下跌破"}</td>
                    <td><strong>${escapeHtml(ev.classification_zh)}</strong></td>
                    <td style="text-align:right;">${formatNumber(brkMag, 2)}% ${ev.exceeds_tolerance ? "✅" : "⚠️未過門檻"}</td>
                    <td>${ev.slope_supports_direction ? "✅ 斜率支持" : "⚠️ 逆斜率"} (${formatNumber(slpVal, 3)}%)</td>
                    <td>${escapeHtml(volNote)}</td>
                    <td>3日:${fmtTrack(f3)}｜5日:${fmtTrack(f5)}｜10日:${fmtTrack(f10)}</td>
                </tr>
            `;
        }).join("");

        granvilleBreakoutBox.innerHTML = `
            <div class="exposure-summary-bar" style="margin-bottom:10px;">
                <span>🔍 <strong>最新突破狀態：</strong>${latest ? `${escapeHtml(latest.breakout_date)} ${escapeHtml(latest.classification_zh)} — ${escapeHtml(latest.status_reason_zh || latest.summary_zh || "")}` : "近期無穿越均線事件"}</span>
                <span>📊 統計：後續確認突破 <strong>${sumObj.confirmed_breakouts ?? bv.confirmed_count ?? 0}</strong> 次｜事後認定假突破 <strong>${sumObj.false_breakouts_post_hoc ?? bv.false_breakout_count ?? 0}</strong> 次｜當日候選待確認 <strong>${sumObj.candidate_breakouts ?? bv.candidate_count ?? 0}</strong> 次</span>
            </div>
            <div class="table-scroll-wrap">
                <table class="audit-table">
                    <thead>
                        <tr>
                            <th>穿越日期</th>
                            <th>方向</th>
                            <th>真假突破狀態分類 (零前視偏誤)</th>
                            <th style="text-align:right;">突破幅度</th>
                            <th>均線斜率支持度</th>
                            <th>量能相對變化 (僅作輔助非唯一條件)</th>
                            <th>後續 3 / 5 / 10 交易日維持追蹤</th>
                        </tr>
                    </thead>
                    <tbody>${rows || '<tr><td colspan="7">近期無穿越均線之事件紀錄</td></tr>'}</tbody>
                </table>
            </div>
        `;
    }

    // ── 9.9 渲染進場、三種停損、減碼與個人持股風控引擎 (POST /api/v1/granville/risk-check) ──
    async function fetchGranvilleRiskCheck(ticker) {
        if (!granvilleTradeRiskBox) return;
        const cfg = getPrivateConfigFromInputs();
        const p = getGranvilleControlParams();
        const rawBudget = budgetInput ? budgetInput.value.trim() : "15000";
        const plannedBudget = Number(rawBudget) > 0 ? Number(rawBudget) : 15000;

        try {
            const resp = await fetch("/api/v1/granville/risk-check", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({
                    ticker,
                    ma_window: p.maWindow,
                    slope_lookback_k: p.slopeK,
                    slope_flat_threshold_pct: p.flatThresh,
                    breakout_confirm_days: p.confirmDays,
                    atr_stop_mult: p.atrMult,
                    planned_budget_twd: plannedBudget,
                    confirmed_cash_twd: cfg.confirmed_cash_twd,
                    cash_as_of_date: cfg.cash_as_of_date,
                    unsettled_commitments_twd: cfg.unsettled_commitments_twd,
                    other_reserves_twd: cfg.other_reserves_twd,
                    emergency_fund_floor_twd: cfg.emergency_fund_floor_twd,
                    monthly_essential_expense_twd: 50000,
                    total_investment_budget_cap_twd: 100000,
                    holdings: cfg.holdings,
                    concentration_policy: cfg.concentration_policy,
                    fee_schedule: {
                        min_commission_twd: cfg.min_commission_twd,
                        slippage_bps: cfg.slippage_bps,
                    },
                }),
            });
            const result = await resp.json();
            if (!resp.ok || !result.success || !result.trade_plan) {
                granvilleTradeRiskBox.innerHTML = `<div class="error-banner-box">無法載入風控檢核：${escapeHtml(result.message || "參數錯誤")}</div>`;
                return;
            }
            renderGranvilleTradeRiskBox(result.trade_plan);
        } catch (err) {
            granvilleTradeRiskBox.innerHTML = `<div class="error-banner-box">風控檢核連線異常：${escapeHtml(err.message)}</div>`;
        }
    }

    function renderGranvilleTradeRiskBox(tp) {
        if (!granvilleTradeRiskBox || !tp) return;
        latestTradePlanForSimple = tp;
        updateSimpleDigestPanel();
        const stops = tp.stop_loss_methods || {};
        const s1 = stops.structure_stop || {};
        const s2 = stops.atr_stop || {};
        const s3 = stops.ma_invalidation_stop || {};
        const rr = tp.risk_reward_analysis || {};
        const loss = tp.estimated_loss_analysis || {};
        const trim = tp.position_trim_guidance || {};
        const pre = tp.portfolio_risk_engine || {};
        const gate = pre.household_gate || {};
        const lt = pre.lookthrough_exposure || {};
        const eqVal = pre.equity_market_value_twd ?? lt.active_equity_total_twd ?? lt.equity_total_floor_twd ?? 0;
        const eqRatio = pre.equity_ratio_pct ?? lt.equity_pct_of_total_assets ?? lt.equity_ratio_pct;
        const cashRatio = pre.cash_ratio_pct ?? lt.cash_ratio_pct ?? (eqRatio !== null && eqRatio !== undefined ? Math.max(0, 100.0 - Number(eqRatio)) : null);
        const tsmc = pre.tsmc_2330_direct_and_indirect || null;

        const isEligible = tp.action_eligibility === "ELIGIBLE_FOR_EVALUATION";
        const bannerClass = isEligible ? "gate-alert-ok" : "gate-alert-warn";

        let trimHtml = "";
        if (trim.asset_class === "MARKET_CAP_ETF") {
            trimHtml = `
                <div class="sentiment-audit-note" style="margin-top:4px;">
                    <strong>${escapeHtml(trim.policy_banner_zh || "")}</strong><br>
                    <span>${escapeHtml(trim.current_action_guidance_zh || "")}</span>
                </div>
            `;
        } else {
            const dims = trim.three_trim_dimensions || [];
            trimHtml = dims.map((d) => `
                <div style="padding:6px 8px; background:rgba(0,0,0,0.22); border-radius:6px; font-size:12px;">
                    <div style="display:flex; justify-content:space-between; gap:8px;">
                        <strong>${escapeHtml(d.name_zh)}</strong>
                        <span>${escapeHtml(d.status_zh)}</span>
                    </div>
                    <div style="color:#94a3b8; margin-top:3px;">${escapeHtml(d.detail_zh)}</div>
                </div>
            `).join("");
        }

        granvilleTradeRiskBox.innerHTML = `
            <div class="alloc-summary-banner ${bannerClass}" style="margin-bottom:12px;">
                <div class="alloc-banner-top">
                    <div>
                        <h4>${escapeHtml(tp.action_eligibility_zh || "")}</h4>
                        <p>🎯 <strong>長期投資目標相符度（預設三年以上、無融資）：</strong>${escapeHtml(tp.long_term_goal_alignment_zh || "")}</p>
                        <p class="methodology-subnote">🚫 ${escapeHtml(tp.no_auto_order_disclaimer_zh || "")}</p>
                    </div>
                    <div class="alloc-totals-box">
                        <div><span>參考進場價格 (最新收盤)：</span><strong>$${formatNumber(tp.reference_entry_price, 2)}</strong></div>
                        <div><span>主參考停損 (${escapeHtml(tp.primary_stop_loss ? tp.primary_stop_loss.label_zh : "--")})：</span><strong style="color:#f87171;">$${formatNumber(tp.primary_stop_loss ? tp.primary_stop_loss.stop_price : null, 2)} (${formatNumber(tp.primary_stop_loss ? tp.primary_stop_loss.risk_pct : 0, 2)}%)</strong></div>
                        <div><span>個人風控核准可執行買進預算：</span><strong style="color:${loss.approved_executable_budget_twd > 0 ? "#10b981" : "#f87171"};">$${formatIntTwd(loss.approved_executable_budget_twd)} (${loss.approved_executable_shares || 0} 股)</strong></div>
                        <div><span>每筆預估損失 (核准股數觸停損)：</span><strong>$${formatIntTwd(loss.estimated_loss_on_approved_shares_twd)}</strong></div>
                    </div>
                </div>
            </div>

            <div class="trade-risk-grid">
                <div class="trade-subcard">
                    <h4>🛑 三種停損方法與技術面失效條件</h4>
                    <div style="font-size:12px;"><strong>${escapeHtml(s1.name_zh || s1.label_zh || "1. 結構停損")}：</strong><code>$${formatNumber(s1.stop_price, 2)}</code> (${formatNumber(s1.distance_pct, 2)}%)<br><span style="color:#94a3b8;">${escapeHtml(s1.invalidation_rule_zh || "")}</span></div>
                    <div style="font-size:12px;"><strong>${escapeHtml(s2.name_zh || s2.label_zh || "2. ATR 停損")}：</strong><code>$${formatNumber(s2.stop_price, 2)}</code> (${formatNumber(s2.distance_pct, 2)}%)<br><span style="color:#94a3b8;">${escapeHtml(s2.invalidation_rule_zh || "")}</span></div>
                    <div style="font-size:12px;"><strong>${escapeHtml(s3.name_zh || s3.label_zh || "3. 均線失效停損")}：</strong><code>$${formatNumber(s3.stop_price, 2)}</code> (${formatNumber(s3.distance_pct, 2)}%)<br><span style="color:#94a3b8;">${escapeHtml(s3.invalidation_rule_zh || "")}</span></div>
                </div>

                <div class="trade-subcard">
                    <h4>⚖️ 風險報酬比 (Risk-Reward) 與每筆預估損失</h4>
                    <div style="font-size:12.5px;">
                        ${rr.has_valid_target_basis
                            ? `✅ <strong>客觀參考空間：</strong><code>$${formatNumber(rr.reference_target_price, 2)}</code>｜<strong>風險報酬比：<code>${formatNumber(rr.risk_reward_ratio, 2)} : 1</code></strong><br><span style="color:#94a3b8;">依據：${escapeHtml(rr.target_basis_zh)}</span>`
                            : `ℹ️ <strong>不捏造目標價聲明：</strong>${escapeHtml(rr.target_basis_zh || "")}`
                        }
                    </div>
                    <div style="font-size:12px; color:#cbd5e1; margin-top:6px; padding-top:6px; border-top:1px solid rgba(255,255,255,0.06);">
                        🧮 <strong>預估損失明細：</strong>${escapeHtml(loss.note_zh || "")}
                    </div>
                </div>

                <div class="trade-subcard">
                    <h4>📉 減碼評估（市值型 ETF 長期保護 vs 個股三維度區分）</h4>
                    ${trimHtml}
                </div>

                <div class="trade-subcard">
                    <h4>🏦 個人持股與家庭安全資金風控 (Portfolio Risk Engine)</h4>
                    <div style="font-size:12px;"><strong>家庭現金底線檢核：</strong>${escapeHtml(gate.gate_status || "--")} — ${escapeHtml(gate.reason_zh || "")}</div>
                    <div style="font-size:12px;"><strong>持股總市值：</strong><code>$${formatIntTwd(eqVal)}</code>｜<strong>股票水位：</strong><code>${eqRatio !== null && eqRatio !== undefined ? formatNumber(eqRatio, 2) + "%" : "待輸入現金與持股"}</code>（現金比重 <code>${cashRatio !== null && cashRatio !== undefined ? formatNumber(cashRatio, 2) + "%" : "--"}</code>）</div>
                    ${tsmc ? `<div style="font-size:12px; color:#93c5fd;">🔬 <strong>2330 台積電直接＋ETF間接總曝險：</strong>直接 $${formatIntTwd(tsmc.direct_value_twd)} ＋ 間接 $${formatIntTwd(tsmc.via_etf_value_twd)} ＝ <strong>$${formatIntTwd(tsmc.total_lookthrough_value_twd)}</strong> (占股票部位 ${formatNumber(tsmc.pct_of_equity_portfolio, 2)}%)</div>` : ""}
                </div>
            </div>
        `;
    }

    // ── 9.10 渲染歷史八大法則訊號列表（支援點擊檢視當時判定依據） ──
    function renderGranvilleHistoricalSignals(signals) {
        if (!granvilleHistoricalSignalsBox) return;
        const rev = (signals || []).slice().reverse();
        if (rev.length === 0) {
            granvilleHistoricalSignalsBox.innerHTML = `<div class="empty-holdings-hint">此均線週期下尚無歷史已確認之八大法則訊號。</div>`;
            return;
        }

        const table = document.createElement("table");
        table.className = "audit-table";
        table.innerHTML = `
            <thead>
                <tr>
                    <th>法則代碼與名稱</th>
                    <th>狀態</th>
                    <th>觸發日</th>
                    <th>確認日</th>
                    <th style="text-align:right;">確認收盤價</th>
                    <th style="text-align:right;">當時均線位置</th>
                    <th style="text-align:right;">當時乖離率</th>
                    <th>當時判定依據摘要（點擊整列查看完整報告）</th>
                </tr>
            </thead>
        `;
        const tbody = document.createElement("tbody");
        rev.forEach((sig) => {
            const tr = document.createElement("tr");
            tr.className = "hist-sig-row";
            tr.setAttribute("tabindex", "0");
            tr.innerHTML = `
                <td><span class="rule-code-pill">${escapeHtml(sig.rule_id)}</span> <strong>${escapeHtml(sig.name_zh || "")}</strong></td>
                <td>${escapeHtml(sig.status_zh || sig.status)}</td>
                <td>${escapeHtml(sig.trigger_date || "--")}</td>
                <td><strong>${escapeHtml(sig.confirm_date || "--")}</strong></td>
                <td style="text-align:right;">$${formatNumber(sig.price_at_confirm, 2)}</td>
                <td style="text-align:right;">$${formatNumber(sig.ma_at_confirm, 2)}</td>
                <td style="text-align:right;">${formatNumber(sig.bias_at_confirm_pct, 2)}%</td>
                <td>${escapeHtml(sig.rationale_zh || "")}</td>
            `;
            tr.addEventListener("click", () => inspectHistoricalSignal(sig));
            tr.addEventListener("keydown", (e) => {
                if (e.key === "Enter" || e.key === " ") {
                    e.preventDefault();
                    inspectHistoricalSignal(sig);
                }
            });
            tbody.appendChild(tr);
        });
        table.appendChild(tbody);
        granvilleHistoricalSignalsBox.innerHTML = "";
        granvilleHistoricalSignalsBox.appendChild(table);
    }

    // ── 9.11 渲染葛蘭碧八大法則逐條歷史回測與 MA20/60/120/200 比較報告 ──
    async function fetchGranvilleBacktestReport(ticker, maWindow, forceRefresh = false) {
        if (!granvilleBacktestBox) return;
        const cfg = getPrivateConfigFromInputs();
        try {
            const qs = new URLSearchParams({
                ma_window: String(maWindow || 200),
                holding_days: "20",
                slippage_bps: String(cfg.slippage_bps || 10),
                min_commission_twd: String(cfg.min_commission_twd || 1),
                force_refresh: forceRefresh ? "true" : "false",
            });
            const resp = await fetch(`/api/v1/granville/backtest/${encodeURIComponent(ticker)}?${qs.toString()}`);
            const result = await resp.json();
            if (!resp.ok || !result.success || !result.granville_backtest) {
                granvilleBacktestBox.innerHTML = `<div class="error-banner-box">無法載入八大法則回測報告</div>`;
                return;
            }
            renderGranvilleBacktestPanel(result.granville_backtest);
        } catch (err) {
            granvilleBacktestBox.innerHTML = `<div class="error-banner-box">八大法則回測載入異常：${escapeHtml(err.message)}</div>`;
        }
    }

    function renderGranvilleBacktestPanel(bt) {
        if (!granvilleBacktestBox || !bt) return;
        const fullRules = bt.rules_backtest_full || [];
        const oosMap = {};
        (bt.rules_backtest_out_of_sample || []).forEach((r) => { oosMap[r.rule_id] = r; });

        const ruleRows = fullRules.map((r) => {
            const oos = oosMap[r.rule_id] || {};
            if (r.status === "INSUFFICIENT_DATA") {
                return `
                    <tr>
                        <td><strong>${escapeHtml(r.rule_id)} ${escapeHtml(r.rule_name_zh || "")}</strong></td>
                        <td colspan="8">⚠️ 樣本不足（${escapeHtml(r.reason_zh || "歷史交易日不足")}，不強行回測）</td>
                    </tr>
                `;
            }
            const oosText = oos.signal_count > 0
                ? `${oos.signal_count} 次｜勝率 ${formatNumber(oos.win_rate_pct, 1)}% (${formatNumber(oos.avg_net_return_pct, 2)}%)`
                : "樣本外期間無觸發";
            return `
                <tr>
                    <td><strong>${escapeHtml(r.rule_id)} ${escapeHtml(r.rule_name_zh || "")}</strong></td>
                    <td style="text-align:right;">${r.signal_count || 0} 次</td>
                    <td style="text-align:right;">${r.win_rate_pct !== null ? formatNumber(r.win_rate_pct, 1) + "%" : "--"}</td>
                    <td style="text-align:right; color:#10b981;">${r.avg_gain_pct !== null ? "+" + formatNumber(r.avg_gain_pct, 2) + "%" : "--"}</td>
                    <td style="text-align:right; color:#f87171;">${r.avg_loss_pct !== null ? formatNumber(r.avg_loss_pct, 2) + "%" : "--"}</td>
                    <td style="text-align:right; color:#f87171;">${r.max_drawdown_pct !== null ? formatNumber(r.max_drawdown_pct, 2) + "%" : "--"}</td>
                    <td style="text-align:right;">${r.avg_holding_days !== null ? formatNumber(r.avg_holding_days, 1) + " 日" : "--"}</td>
                    <td style="text-align:right;">${r.profit_factor !== null ? formatNumber(r.profit_factor, 2) : "--"}</td>
                    <td>${oosText}</td>
                </tr>
            `;
        }).join("");

        const maCompRows = (bt.ma_windows_comparison || []).map((m) => {
            if (m.status === "INSUFFICIENT_DATA") {
                return `
                    <tr>
                        <td><strong>${escapeHtml(m.label_zh)}</strong></td>
                        <td colspan="6">⚠️ 樣本不足：${escapeHtml(m.reason_zh || "")}</td>
                    </tr>
                `;
            }
            return `
                <tr>
                    <td><strong>${escapeHtml(m.label_zh)}</strong></td>
                    <td style="text-align:right;">${m.total_buy_signals || 0} 次</td>
                    <td style="text-align:right;">${m.combined_win_rate_pct !== null ? formatNumber(m.combined_win_rate_pct, 1) + "%" : "--"}</td>
                    <td style="text-align:right;">${m.avg_return_per_signal_pct !== null ? formatNumber(m.avg_return_per_signal_pct, 2) + "%" : "--"}</td>
                    <td style="text-align:right; color:#f87171;">${m.max_drawdown_pct !== null ? formatNumber(m.max_drawdown_pct, 2) + "%" : "--"}</td>
                    <td style="text-align:right;">${m.profit_factor !== null ? formatNumber(m.profit_factor, 2) : "--"}</td>
                    <td style="text-align:right; font-weight:700;">${m.buy_and_hold_return_pct !== null ? (m.buy_and_hold_return_pct > 0 ? "+" : "") + formatNumber(m.buy_and_hold_return_pct, 2) + "%" : "--"}</td>
                </tr>
            `;
        }).join("");

        const pFull = bt.periods ? bt.periods.full_period : {};
        const pIn = bt.periods ? bt.periods.in_sample_70pct : {};
        const pOos = bt.periods ? bt.periods.out_of_sample_30pct : {};
        const spec = bt.execution_and_anti_leakage_spec || {};

        granvilleBacktestBox.innerHTML = `
            <div class="backtest-meta-bar">
                <span>📅 全樣本區間：<strong>${escapeHtml(pFull.start || "--")} ~ ${escapeHtml(pFull.end || "--")} (${pFull.days || 0} 日)</strong></span>
                <span>🧪 樣本內訓練 (70%)：<strong>${escapeHtml(pIn.start || "--")} ~ ${escapeHtml(pIn.end || "--")}</strong></span>
                <span>🔬 樣本外驗證 (OOS 30%)：<strong>${escapeHtml(pOos.start || "--")} ~ ${escapeHtml(pOos.end || "--")}</strong></span>
            </div>
            <div class="table-scroll-wrap" style="margin-top:10px;">
                <table class="audit-table">
                    <thead>
                        <tr>
                            <th>八大法則 (主均線 MA${escapeHtml(bt.primary_ma_window)})</th>
                            <th style="text-align:right;">訊號次數</th>
                            <th style="text-align:right;">勝率 (扣成本)</th>
                            <th style="text-align:right;">平均獲利</th>
                            <th style="text-align:right;">平均虧損</th>
                            <th style="text-align:right;">單筆最大回撤</th>
                            <th style="text-align:right;">平均持有天數</th>
                            <th style="text-align:right;">獲利因子 (PF)</th>
                            <th>樣本外 (OOS 30%) 驗證表現</th>
                        </tr>
                    </thead>
                    <tbody>${ruleRows}</tbody>
                </table>
            </div>
            <h4 class="breakdown-title" style="margin-top:14px;">📊 四大均線週期 (MA20 / MA60 / MA120 / MA200) 順勢買訊 (B1~B3) 與買進持有 (Buy &amp; Hold) 績效對照</h4>
            <div class="table-scroll-wrap">
                <table class="audit-table">
                    <thead>
                        <tr>
                            <th>均線週期</th>
                            <th style="text-align:right;">順勢買訊總次數 (B1~B3)</th>
                            <th style="text-align:right;">綜合勝率</th>
                            <th style="text-align:right;">單次平均淨報酬 (${escapeHtml(bt.holding_horizon_days || 20)}日持有)</th>
                            <th style="text-align:right;">最大回撤 (MDD)</th>
                            <th style="text-align:right;">獲利因子 (Profit Factor)</th>
                            <th style="text-align:right;">同期間買進持有 (Buy &amp; Hold) 還原總報酬</th>
                        </tr>
                    </thead>
                    <tbody>${maCompRows}</tbody>
                </table>
            </div>
            <div class="backtest-honest-note">
                ⚖️ <strong>回測防前視偏誤與方法論揭露：</strong>
                1. 執行時點：${escapeHtml(spec.execution_timing || "")}｜
                2. 滾動百分位：${escapeHtml(spec.rolling_percentile_window || "")}｜
                3. 除權息處理：${escapeHtml(spec.corporate_action_handling || "")}<br>
                ⚠️ ${escapeHtml(spec.overfitting_disclaimer_zh || "")}
            </div>
        `;
    }

    // ── 9.12 台灣、美國、韓國、日本四國股匯市交叉風險監控 (/api/v1/global-markets) ──
    async function loadGlobalMarketsMonitor(forceRefresh = false) {
        if (!globalMarketsContentBox) return;
        try {
            if (globalSyncBadge) globalSyncBadge.textContent = "同步四國市場中...";
            const resp = await fetch(`/api/v1/global-markets${forceRefresh ? "?force_refresh=true" : ""}`);
            const result = await resp.json();
            if (!resp.ok || !result.success || !result.global_markets) {
                throw new Error(result.message || "無法載入跨市場監控資料");
            }
            renderGlobalMarketsMonitor(result.global_markets);
        } catch (err) {
            if (globalSyncBadge) globalSyncBadge.textContent = "跨市場同步異常";
            globalMarketsContentBox.innerHTML = `<div class="error-banner-box">⚠️ 無法載入台美韓日市場監控：${escapeHtml(err.message)}</div>`;
        }
    }

    function renderGlobalMarketsMonitor(gm) {
        if (!globalMarketsContentBox || !gm) return;
        const sync = gm.synchronization_check || {};
        const markets = gm.markets || {};
        const riskNotes = gm.cross_market_risk_notes_zh || [];
        if (riskNotes.length > 0) {
            latestGlobalSummaryForSimple = riskNotes[0];
            updateSimpleDigestPanel();
        }

        if (globalSyncBadge) {
            globalSyncBadge.textContent = sync.is_same_trading_date
                ? "✅ 四國最新交易日期一致"
                : "⚠️ 跨市場資料時間不一致 (時區/休市差異)";
        }

        const regionOrder = [
            { key: "TW", title: "🇹🇼 台灣市場 (TWSE / TPEx / 外資 / 台幣)", tz: "Asia/Taipei" },
            { key: "US", title: "🇺🇸 美國市場 (S&P 500 / Nasdaq / SOX / VIX / 10Y / DXY)", tz: "America/New_York" },
            { key: "KR", title: "🇰🇷 韓國市場 (KOSPI / USD/KRW / 三星電子 / SK海力士)", tz: "Asia/Seoul" },
            { key: "JP", title: "🇯🇵 日本市場 (Nikkei 225 / TOPIX / USD/JPY)", tz: "Asia/Tokyo" },
        ];

        const countryCardsHtml = regionOrder.map((reg) => {
            const items = markets[reg.key] || [];
            const itemBoxes = items.map((it) => {
                const pct = it.pct_change;
                const pctStr = (pct !== null && pct !== undefined && Number.isFinite(Number(pct)))
                    ? `${pct > 0 ? "+" : ""}${Number(pct).toFixed(2)}%`
                    : "";
                const pctClass = pct > 0 ? "diff-positive" : pct < 0 ? "diff-negative" : "";
                const valStr = (it.latest_value !== null && it.latest_value !== undefined)
                    ? `${formatNumber(it.latest_value, 2)} ${escapeHtml(it.unit || "")}`
                    : "暫無資料";

                return `
                    <div class="gm-item-box">
                        <div class="gm-item-top">
                            <span class="gm-item-label">${escapeHtml(it.name_zh)} <code>${escapeHtml(it.symbol)}</code></span>
                            <span class="gm-item-val">${valStr} <span class="${pctClass}">${pctStr}</span></span>
                        </div>
                        <div class="gm-item-meta">
                            📌 來源：${escapeHtml(it.source_name || "--")}｜狀態：<strong>${escapeHtml(it.status_label_zh || it.status)}</strong><br>
                            🕒 市場資料時間：<code>${escapeHtml(it.market_time_iso ? it.market_time_iso.slice(0, 19).replace("T", " ") : (it.as_of_date || "--"))}</code> (${escapeHtml(it.timezone)})<br>
                            🔄 系統取得時間：<code>${escapeHtml(it.fetched_at_iso ? it.fetched_at_iso.slice(11, 19) : "--")}</code>｜更新頻率：${escapeHtml(it.update_frequency || "--")}
                        </div>
                    </div>
                `;
            }).join("");

            return `
                <div class="country-market-card">
                    <div class="country-card-title">
                        <span>${reg.title}</span>
                        <span class="badge">${escapeHtml(reg.tz)}</span>
                    </div>
                    ${itemBoxes}
                </div>
            `;
        }).join("");

        globalMarketsContentBox.innerHTML = `
            <div class="alloc-summary-banner ${sync.is_same_trading_date ? "gate-alert-ok" : "gate-alert-warn"}" style="margin-bottom:12px;">
                <div>
                    <h4>🕒 跨市場交易日與時區同步檢核</h4>
                    <p>${escapeHtml(sync.warning_zh || "")}</p>
                    <p style="margin-top:6px; color:#93c5fd;"><strong>🧭 台美韓日股匯市交叉風險判斷：</strong>${riskNotes.map((n) => escapeHtml(n)).join("；")}</p>
                </div>
            </div>
            <div class="global-markets-grid">
                ${countryCardsHtml}
            </div>
        `;
    }

    // 綁定葛蘭碧參數控制台按鈕
    if (runGranvilleBtn) {
        runGranvilleBtn.addEventListener("click", () => {
            if (isCurrentTickerValid) {
                fetchGranvilleSuite(activeTicker, false);
            }
        });
    }
    if (granvilleMaSelect) {
        granvilleMaSelect.addEventListener("change", () => {
            if (isCurrentTickerValid) {
                fetchGranvilleSuite(activeTicker, false);
            }
        });
    }
    if (toggleRuleMarkersChk) {
        toggleRuleMarkersChk.addEventListener("change", () => {
            if (latestGranvilleSnapshot && latestGranvilleSnapshot.granville) {
                renderGranvilleChart(
                    latestGranvilleSnapshot.code,
                    latestGranvilleSnapshot.name,
                    latestGranvilleSnapshot.granville
                );
            }
        });
    }

    // ═══════════════════════════════════════════════════════════════════════════
    // 10. V8.0 市場體制自適應買賣、多摺滾動步進回測與三層風控前端串接
    // ═══════════════════════════════════════════════════════════════════════════
    const simpleV8RegimeBadgeRow = document.getElementById("simpleV8RegimeBadgeRow");
    const simpleHoldingsPnlStrip = document.getElementById("simpleHoldingsPnlStrip");
    const v8StatusBadge = document.getElementById("v8StatusBadge");
    const v8StrategyBox = document.getElementById("v8StrategyBox");
    const v8RiskAuditBox = document.getElementById("v8RiskAuditBox");
    const v8WalkforwardBox = document.getElementById("v8WalkforwardBox");
    const v8RiskPctInput = document.getElementById("v8RiskPctInput");
    const v8DrawdownInput = document.getElementById("v8DrawdownInput");
    const v8TsmcLimitInput = document.getElementById("v8TsmcLimitInput");
    const runV8RiskAuditBtn = document.getElementById("runV8RiskAuditBtn");

    let latestV8Strategy = null;
    let latestV8RiskAudit = null;

    const DEFAULT_AVG_COST_MAP = {
        "0050": 93.03,
        "006208": 207.7,
        "009816": 14.05,
        "2308": 1129.9,
        "2330": 2163.58,
        "2383": 3585.85,
        "2454": 3802.11,
    };

    function updateSimpleHoldingsPnlStrip() {
        if (!simpleHoldingsPnlStrip) return;
        const cfg = getPrivateConfigFromInputs();
        const hMap = cfg.holdings || {};
        const priceByCode = {};
        (watchlistCache || []).forEach((w) => {
            if (w && w.code && Number.isFinite(Number(w.current_price))) {
                priceByCode[w.code] = Number(w.current_price);
            }
        });

        let totalCost = 0;
        let totalMkt = 0;
        let matchedCount = 0;
        Object.keys(hMap).forEach((code) => {
            const sh = Number(hMap[code] || 0);
            const p = priceByCode[code];
            const avgC = DEFAULT_AVG_COST_MAP[code];
            if (sh > 0 && p > 0) {
                totalMkt += sh * p;
                if (avgC > 0) totalCost += sh * avgC;
                matchedCount += 1;
            }
        });

        if (matchedCount === 0) {
            simpleHoldingsPnlStrip.innerHTML = `<span>💼 尚未設定持股明細或行情同步中（可點上方「一鍵載入我的參考持股與現金」）。</span>`;
            return;
        }
        const pnl = totalCost > 0 ? totalMkt - totalCost : 0;
        const pnlPct = totalCost > 0 ? (pnl / totalCost) * 100.0 : 0;
        const pnlClass = pnl >= 0 ? "diff-positive" : "diff-negative";
        const ddVal = pnlPct < 0 ? Math.abs(pnlPct) : 0;
        if (v8DrawdownInput && totalCost > 0) {
            v8DrawdownInput.value = ddVal.toFixed(2);
        }

        simpleHoldingsPnlStrip.innerHTML = `
            <span>💼 <strong>目前 ${matchedCount} 檔持股即時估值：</strong>市值 <strong>$${formatIntTwd(totalMkt)}</strong>` +
            (totalCost > 0 ? `｜參考成本 <strong>$${formatIntTwd(totalCost)}</strong>｜帳面損益 <strong class="${pnlClass}">${pnl >= 0 ? "+" : ""}$${formatIntTwd(pnl)} (${pnlPct >= 0 ? "+" : ""}${formatNumber(pnlPct, 2)}%)</strong>` : "") +
            `</span>
            <span style="font-size:12px; color:#94a3b8;">V8.0 組合回撤熔斷線：8% 警戒減半 / 15% 熔斷暫停</span>
        `;
    }

    function updateSimpleV8Pills() {
        if (!simpleV8RegimeBadgeRow) return;
        const pills = [];
        if (latestV8Strategy && latestV8Strategy.regime) {
            const r = latestV8Strategy.regime;
            const cls = r.current === "BULL_TREND" ? "pill-ok" : (r.current === "HIGH_VOL_CRISIS" || r.current === "BEAR_TREND" ? "pill-danger" : "pill-warn");
            pills.push(`<span class="v8-mini-pill ${cls}">🤖 V8體制：${escapeHtml(r.label_zh || r.current)}</span>`);
            if (latestV8Strategy.entry_signal) {
                pills.push(`<span class="v8-mini-pill">🎯 V8訊號：${escapeHtml(latestV8Strategy.entry_signal.label_zh || latestV8Strategy.entry_signal.signal)}</span>`);
            }
        }
        if (latestV8RiskAudit && latestV8RiskAudit.layer3_drawdown_and_concentration) {
            const l3 = latestV8RiskAudit.layer3_drawdown_and_concentration;
            const cb = l3.circuit_breaker || {};
            const cbCls = cb.status === "NORMAL" ? "pill-ok" : (cb.status === "CIRCUIT_BREAKER_HALT" ? "pill-danger" : "pill-warn");
            pills.push(`<span class="v8-mini-pill ${cbCls}">🛡️ 回撤護欄：${escapeHtml(cb.status || "NORMAL")} (${formatNumber(cb.drawdown_pct, 2)}%)</span>`);
            if (l3.tsmc_2330_exposure) {
                const tPct = l3.tsmc_2330_exposure.pct_of_equity_portfolio;
                const tCls = l3.tsmc_concentration_alert ? "pill-warn" : "pill-ok";
                pills.push(`<span class="v8-mini-pill ${tCls}">🔬 2330穿透：${formatNumber(tPct, 1)}%</span>`);
            }
        }
        simpleV8RegimeBadgeRow.innerHTML = pills.join("");
    }

    async function fetchV8QuantSuite(ticker, forceRefresh = false) {
        if (!v8StrategyBox) return;
        try {
            if (v8StatusBadge) v8StatusBadge.textContent = `${ticker} V8.0 運算中...`;
            const resp = await fetch(`/api/v1/v8/strategy/${encodeURIComponent(ticker)}?force_refresh=${forceRefresh ? "true" : "false"}`);
            const res = await resp.json();
            if (resp.ok && res.success && res.strategy) {
                latestV8Strategy = res.strategy;
                renderV8StrategyBox(res.strategy);
                updateSimpleV8Pills();
            }
        } catch (err) {
            if (v8StrategyBox) v8StrategyBox.innerHTML = `<div class="error-banner-box">V8.0 策略引擎連線異常：${escapeHtml(err.message)}</div>`;
        }

        await fetchV8RiskAudit(ticker);
        await fetchV8Walkforward(ticker, forceRefresh);
    }

    function renderV8StrategyBox(st) {
        if (!v8StrategyBox || !st) return;
        const reg = st.regime || {};
        const sig = st.entry_signal || {};
        const ex = st.exit_framework || {};
        if (v8StatusBadge) {
            v8StatusBadge.textContent = `${st.code}｜${reg.current || "--"}｜${sig.signal || "--"}`;
        }
        v8StrategyBox.innerHTML = `
            <div class="v8-metrics-grid">
                <div class="trade-subcard">
                    <h4>🧭 市場體制分類 (Point-in-Time)</h4>
                    <div style="font-size:14px; font-weight:700; color:#f8fafc;">${escapeHtml(reg.label_zh || reg.current)}</div>
                    <div style="font-size:12px; color:#cbd5e1;">${escapeHtml(reg.rationale_zh || "")}</div>
                    <div style="font-size:11.5px; color:#94a3b8;">ADX14: <code>${formatNumber(reg.adx14, 1)}</code>｜ATR%: <code>${formatNumber(reg.atr_pct, 2)}%</code>｜近20日回撤: <code>${formatNumber(reg.rolling_20d_drawdown_pct, 2)}%</code></div>
                </div>
                <div class="trade-subcard">
                    <h4>🎯 多因子共振進場訊號</h4>
                    <div style="font-size:14px; font-weight:700; color:#f8fafc;">${escapeHtml(sig.label_zh || sig.signal)}</div>
                    <div style="font-size:12px; color:#cbd5e1;">${escapeHtml(sig.rationale_zh || "")}</div>
                </div>
                <div class="trade-subcard">
                    <h4>🛑 三段式動態出場與 Chandelier 移動停利</h4>
                    <div style="font-size:12px;">1. 初始硬性停損：<code>$${formatNumber(ex.initial_hard_stop, 2)}</code></div>
                    <div style="font-size:12px;">2. Chandelier 啟動價 (+1.5x ATR)：<code>$${formatNumber(ex.chandelier_activation_price, 2)}</code></div>
                    <div style="font-size:12px; color:#93c5fd;">3. ${escapeHtml(ex.etf_protection_note_zh || "")}</div>
                </div>
            </div>
        `;
    }

    async function fetchV8RiskAudit(ticker) {
        if (!v8RiskAuditBox) return;
        const cfg = getPrivateConfigFromInputs();
        const riskPct = Math.max(0.1, Math.min(10.0, parseFloat(v8RiskPctInput ? v8RiskPctInput.value : "1.5") || 1.5));
        const ddPct = Math.max(0.0, Math.min(90.0, parseFloat(v8DrawdownInput ? v8DrawdownInput.value : "0") || 0));
        const tsmcLimit = Math.max(10.0, Math.min(100.0, parseFloat(v8TsmcLimitInput ? v8TsmcLimitInput.value : "50") || 50));
        const plannedBudget = Number(budgetInput ? budgetInput.value : 15000) || 15000;

        try {
            const resp = await fetch("/api/v1/v8/risk-audit", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({
                    ticker,
                    confirmed_cash_twd: cfg.confirmed_cash_twd,
                    cash_as_of_date: cfg.cash_as_of_date,
                    unsettled_commitments_twd: cfg.unsettled_commitments_twd,
                    other_reserves_twd: cfg.other_reserves_twd,
                    emergency_fund_floor_twd: cfg.emergency_fund_floor_twd,
                    requested_budget_twd: plannedBudget,
                    risk_per_trade_pct: riskPct,
                    current_drawdown_pct: ddPct,
                    holdings: cfg.holdings,
                    tsmc_warning_threshold_pct: tsmcLimit,
                    fee_schedule: {
                        min_commission_twd: cfg.min_commission_twd,
                        slippage_bps: cfg.slippage_bps,
                    },
                }),
            });
            const res = await resp.json();
            if (resp.ok && res.success && res.risk_audit) {
                latestV8RiskAudit = res.risk_audit;
                renderV8RiskAuditBox(res.risk_audit);
                updateSimpleV8Pills();
            }
        } catch (err) {
            if (v8RiskAuditBox) v8RiskAuditBox.innerHTML = `<div class="error-banner-box">V8.0 三層風控檢核異常：${escapeHtml(err.message)}</div>`;
        }
    }

    function renderV8RiskAuditBox(ra) {
        if (!v8RiskAuditBox || !ra) return;
        const l1 = ra.layer1_household_gate || {};
        const l2 = ra.layer2_atr_position_sizing || {};
        const l3 = ra.layer3_drawdown_and_concentration || {};
        const cb = l3.circuit_breaker || {};
        const tsmc = l3.tsmc_2330_exposure;

        const isOk = ra.overall_status === "APPROVED";
        v8RiskAuditBox.innerHTML = `
            <div class="alloc-summary-banner ${isOk ? "gate-alert-ok" : "gate-alert-warn"}" style="margin-bottom:12px;">
                <div class="alloc-banner-top">
                    <div>
                        <h4>${escapeHtml(ra.summary_zh || "")}</h4>
                        <p>最終約束層級：<code>${escapeHtml(ra.binding_constraint || "--")}</code>｜${escapeHtml(ra.no_auto_order_disclaimer_zh || "")}</p>
                    </div>
                    <div class="alloc-totals-box">
                        <div><span>三層風控最終核准股數：</span><strong>${ra.approved_shares || 0} 股</strong></div>
                        <div><span>核准買進總金額 (含費)：</span><strong style="color:#10b981;">$${formatIntTwd(ra.approved_budget_twd)}</strong></div>
                        <div><span>單筆觸及停損最大預估損失：</span><strong style="color:#f87171;">$${formatIntTwd(ra.estimated_max_loss_twd)}</strong></div>
                    </div>
                </div>
            </div>
            <div class="v8-metrics-grid">
                <div class="trade-subcard">
                    <h4>① 第一層：家庭 45 萬底線</h4>
                    <div style="font-size:12px;">狀態：<strong>${escapeHtml(l1.gate_status || "--")}</strong></div>
                    <div style="font-size:12px;">現金底線上限股數：<code>${l1.cash_floor_max_shares || 0} 股</code>（額度 $${formatIntTwd(l1.cash_floor_allowable_budget_twd)}）</div>
                </div>
                <div class="trade-subcard">
                    <h4>② 第二層：ATR 波動動態倉位</h4>
                    <div style="font-size:12px;">單筆風險上限 (${formatNumber(l2.risk_per_trade_pct, 1)}%)：<code>$${formatIntTwd(l2.risk_budget_twd)}</code></div>
                    <div style="font-size:12px;">每股風險距離：<code>$${formatNumber(l2.risk_per_share_twd, 2)}</code>｜波動預算股數：<code>${l2.atr_risk_budget_shares || 0} 股</code></div>
                </div>
                <div class="trade-subcard">
                    <h4>③ 第三層：回撤熔斷與 2330 穿透</h4>
                    <div style="font-size:12px;">${escapeHtml(cb.label_zh || "--")}</div>
                    ${tsmc ? `<div style="font-size:12px; color:${l3.tsmc_concentration_alert ? "#fbbf24" : "#93c5fd"};">2330 穿透：<strong>$${formatIntTwd(tsmc.total_lookthrough_value_twd)}</strong>（占股票 ${formatNumber(tsmc.pct_of_equity_portfolio, 2)}%）</div>` : ""}
                    ${l3.tsmc_concentration_warning_zh ? `<div class="rule-risk-tag">${escapeHtml(l3.tsmc_concentration_warning_zh)}</div>` : ""}
                </div>
            </div>
        `;
    }

    async function fetchV8Walkforward(ticker, forceRefresh = false) {
        if (!v8WalkforwardBox) return;
        try {
            const resp = await fetch(`/api/v1/v8/walkforward/${encodeURIComponent(ticker)}?include_perturbation=false&force_refresh=${forceRefresh ? "true" : "false"}`);
            const res = await resp.json();
            if (!resp.ok || !res.success || !res.walkforward) {
                v8WalkforwardBox.innerHTML = `<div class="error-banner-box">無法載入 V8.0 多摺滾動步進回測</div>`;
                return;
            }
            const wf = res.walkforward;
            if (wf.status !== "OK") {
                v8WalkforwardBox.innerHTML = `<div class="empty-holdings-hint">⚠️ ${escapeHtml(wf.message_zh || "樣本不足，不強行回測。")}</div>`;
                return;
            }
            const m = wf.overall_oos_metrics || {};
            const pert = res.perturbation_check && res.perturbation_check.sensitivity_summary ? res.perturbation_check.sensitivity_summary : null;
            const foldRows = (wf.folds || []).map((f) => {
                const fm = f.metrics || {};
                return `
                    <tr>
                        <td><strong>Fold ${f.fold_id}</strong></td>
                        <td>${escapeHtml(f.oos_period.start)} ~ ${escapeHtml(f.oos_period.end)}</td>
                        <td style="text-align:right;">${fm.signal_count || 0} 次</td>
                        <td style="text-align:right; color:${(fm.total_return_pct || 0) >= 0 ? "#10b981" : "#f87171"};">${formatNumber(fm.total_return_pct, 2)}%</td>
                        <td style="text-align:right; color:#f87171;">${formatNumber(fm.max_drawdown_pct, 2)}%</td>
                        <td style="text-align:right;">${formatNumber(fm.sharpe_ratio, 2)}</td>
                        <td style="text-align:right;">${formatNumber(fm.buy_and_hold_return_pct, 2)}%</td>
                    </tr>
                `;
            }).join("");

            v8WalkforwardBox.innerHTML = `
                <div class="backtest-meta-bar">
                    <span>📊 全樣本外 OOS (${m.total_folds || 0} 摺)：報酬 <strong>${formatNumber(m.total_return_pct, 2)}%</strong> (CAGR ${formatNumber(m.cagr_pct, 2)}%)</span>
                    <span>📉 MDD <strong>${formatNumber(m.max_drawdown_pct, 2)}%</strong>｜Sharpe <strong>${formatNumber(m.sharpe_ratio, 3)}</strong>｜Sortino <strong>${formatNumber(m.sortino_ratio, 3)}</strong>｜Calmar <strong>${formatNumber(m.calmar_ratio, 3)}</strong></span>
                    <span>⚖️ 同期間 Buy &amp; Hold：<strong>${formatNumber(m.buy_and_hold_return_pct, 2)}%</strong></span>
                </div>
                <div class="table-scroll-wrap" style="margin-top:10px;">
                    <table class="audit-table">
                        <thead>
                            <tr>
                                <th>滾動摺次</th>
                                <th>樣本外 (OOS) 區間</th>
                                <th style="text-align:right;">交易次數</th>
                                <th style="text-align:right;">OOS 報酬率</th>
                                <th style="text-align:right;">最大回撤 (MDD)</th>
                                <th style="text-align:right;">Sharpe (Rf=1.5%)</th>
                                <th style="text-align:right;">同期 Buy &amp; Hold</th>
                            </tr>
                        </thead>
                        <tbody>${foldRows}</tbody>
                    </table>
                </div>
                <div class="backtest-honest-note">
                    ${pert ? `🔬 <strong>參數穩健度 (ATR 1.5x/2.0x/2.5x)：</strong>${escapeHtml(pert.assessment_zh)}（報酬區間差 ${formatNumber(pert.return_spread_pct, 2)}%）<br>` : ""}
                    ⚖️ ${escapeHtml(wf.execution_and_anti_leakage_spec ? wf.execution_and_anti_leakage_spec.overfitting_disclaimer_zh : "")}
                </div>
            `;
        } catch (err) {
            v8WalkforwardBox.innerHTML = `<div class="error-banner-box">V8.0 步進回測載入異常：${escapeHtml(err.message)}</div>`;
        }
    }

    if (runV8RiskAuditBtn) {
        runV8RiskAuditBtn.addEventListener("click", () => {
            if (isCurrentTickerValid) fetchV8RiskAudit(activeTicker);
        });
    }

    // ── 初始啟動流程 (預設開啟「簡易白話模式」，一鍵可切換完整專業模式) ──
    switchDashboardViewMode("simple");
    loadPrivateConfigFromStorage();
    renderLocalTxHistory();
    loadTranchesState();
    loadWatchlistOverview(false);
    loadGlobalMarketsMonitor(false);
    selectTargetTicker("2330.TW", false);
});
