# 台股 LINE 早報可靠投遞：外部排程、補送及單日防重複

## 1. 運作方式（Asia/Taipei）

| 時間（週一至週五） | 動作 |
|---|---|
| 08:30 | 外部排程主觸發，GitHub 原生排程亦保留作備援 |
| 08:35、08:45、08:55 | 自動補送；即使各個觸發來源都成功啟動，也只允許 LINE 受理一則訊息 |
| 09:05 | 若整個早上尚未受理，發送一則延遲警示；不以盤前名義送出盤中、盤後報價 |
| 其餘時間 | 08:30 前、週六日略過；開盤後的補送一律轉成警示 |

外部排程使用 GitHub REST API 的 workflow_dispatch，而不依賴 GitHub 的 schedule 事件。兩條觸發路徑共用既有 GitHub Actions runner 及 Secrets，因此不須重設 LINE 金鑰、User ID 或持股 JSON；但若 GitHub Actions runner 整體故障，兩路仍可能同時受影響。外部排程不提供硬性準時或裝置送達 SLA。

## 2. 啟用外部排程（推薦 cron-job.org；也可使用支援 POST 的排程服務）

### A. 產生專用 GitHub fine-grained personal access token

1. 登入 GitHub，開啟 https://github.com/settings/personal-access-tokens/new 。
2. Token name 可填 `External LINE briefing scheduler`；設定合適的期限，並於到期前更新排程器的 token。
3. Resource owner 選自己的帳號；Repository access 選 Only select repositories，僅選 `2026investment-analysis`。
4. Repository permissions 的 **Actions：Read and write**；其餘保持最小權限（Metadata Read-only 為必要預設）。
5. 產生後立即直接貼入外部排程器的 Authorization header。**不要放入 Git、公開日誌、網址參數或聊天對話。**

### B. 設定外部 HTTP 排程

在 https://console.cron-job.org/ 登入／註冊後建立兩項 cron job，使用同一組 HTTP 設定：

- URL: `https://api.github.com/repos/samcct-bit/2026investment-analysis/actions/workflows/morning-line-briefing.yml/dispatches`
- HTTP method: **POST**
- 時區 Asia/Taipei（UTC+8）
- Headers:
  - `Authorization: Bearer <專用 GitHub fine-grained PAT>`
  - `Accept: application/vnd.github+json`
  - `Content-Type: application/json`
  - `User-Agent: stock-briefing-scheduler`
- Request body:

  ```json
  {"ref":"master","inputs":{"mode":"send"}}
  ```

排程 1：星期一到五的 08:30、08:35、08:45、08:55（等效 cron `30,35,45,55 8 * * 1-5`）。
排程 2：星期一到五的 09:05（等效 cron `5 9 * * 1-5`）。

如以 UTC 設定，排程分別為 `30,35,45,55 0 * * 1-5` 及 `5 1 * * 1-5`。不要同時套用台北時區與 UTC 時間。

外部服務每次觸發都呼叫一次 GitHub，不需要讀取前一次的狀態；LINE 伺服器端的 retry key 提供最終防重複。HTTP 204（或服務回傳成功狀態）只代表 GitHub 接受觸發，**不代表 LINE 已受理**。請在外部服務啟用失敗通知（如果有），並確認 Actions 執行結果。

### C. 安全測試（不推播 LINE）

第一次測試時，暫時將 POST body 改為：

```json
{"ref":"master","inputs":{"mode":"check"}}
```

使用 cron-job.org 的測試按鈕或在 GitHub Actions 的 Run workflow 選 `check`。確認工作流程完成，並顯示 `[BRIEFING_CHECK]`（不讀持股、不呼叫市場資料、不推播）。完成後把 body 改回 `send` 並儲存排程。不要在開盤後直接測試 send，以免發出真實的延遲警示。

## 3. 防重複與失敗重試

- 根據台北日期、目的用戶與固定服務名稱計算同一天一致的 UUID，傳給 LINE Messaging API 的 `X-Line-Retry-Key`，不受 runner 重啟或觸發來源影響。
- HTTP 200 = LINE 受理。HTTP 409 且有 `x-line-accepted-request-id` = 某次相同 retry key 已被 LINE 受理，當日無需再傳（不是失敗）。
- HTTP 429、5xx（500、502、503、504）及暫時性連線錯誤：同一 key 做最多三次嘗試，並遞增等待。其他錯誤留給下一次排程，避免不必要的立即重試。
- 若報表生成期間跨過 09:00，改送延遲通知。若當日先前已成功受理，連警示也不會重複送出。
- UUID 每日變更，不儲存私人資料；LINE retry key 受理後 24 小時有效，因此僅允許當地同日內重試。GitHub 工作流程比對 run 建立日與當地日期，跨日 runner 不發送。
- HTTP 200/409 能證明 API 受理，不能保證收件手機當下收到或顯示通知。若變更 LINE 收件者或換用不同 Messaging API channel，同日冪等範圍也可能改變。
- 週一至週五排程沿用舊設定，未額外承諾自動辨識證交所臨時休市或 2027 全年休市日。
- GitHub Actions 公開執行紀錄僅印簡單的投遞狀態，**不得印出完整持股報表、成本、LINE 金鑰、收件者 ID 或錯誤本文**。

## 4. 查看紀錄

https://github.com/samcct-bit/2026investment-analysis/actions/workflows/morning-line-briefing.yml

狀態 `LINE_ACCEPTED_BRIEFING` = 受理早報；`LINE_ALREADY_ACCEPTED_TODAY` = 今日先前已受理（自動防重複）；`LINE_ACCEPTED_LATE_NOTICE` = 受理延遲通知；`FAILED_*` = 本次失敗，下一次排程會重試。

### 離線測試

```sh
python -m unittest discover -s tests -p test_briefing_delivery.py -v
```

測試使用假的 LINE transport 和測試日期，不會傳送任何訊息。

官方 LINE Retry Key 文件：https://developers.line.biz/en/docs/messaging-api/retrying-api-request/
