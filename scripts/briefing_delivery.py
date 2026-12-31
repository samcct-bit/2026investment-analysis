"""台股 LINE 早報投遞層：台北時間守門、LINE 伺服器端同日冪等與安全重試。

不保存持股或 LINE 金鑰，不將訊息、收件人、HTTP 回應內容印到日誌。
所有觸發來源（外部 workflow_dispatch、GitHub schedule、本機）共用同日 retry key。
LINE 的重試鍵有效期為首次受理後 24 小時；本服務只在同一台北日期內重試。
"""

from __future__ import annotations

import json
import time
import uuid
from datetime import date, datetime, time as clock_time
from typing import Callable
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

TZ_TAIPEI = ZoneInfo("Asia/Taipei")
START = clock_time(8, 30)
MARKET_OPEN = clock_time(9, 0)
LINE_PUSH_URL = "https://api.line.me/v2/bot/message/push"


def local_now() -> datetime:
    return datetime.now(TZ_TAIPEI)


def window(now: datetime) -> str:
    current = now.astimezone(TZ_TAIPEI)
    if current.weekday() >= 5:
        return "skip_weekend"
    if current.time() < START:
        return "skip_early"
    if current.time() < MARKET_OPEN:
        return "briefing"
    return "late_notice"


def daily_retry_key(day: date, user_id: str) -> str:
    # 同一服務、收件人及本地日使用同一 UUID；跨日、跨收件人不同。
    # 不包含報表內容、股數、金鑰或觸發來源，故跨流程/跨重啟一致。
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"2026investment-analysis:line-morning:v1:{user_id}:{day.isoformat()}"))


def late_notice(day: date) -> str:
    return (
        f"⚠️ 台股盤前早報延遲通知（{day.isoformat()} 台北時間）\n"
        "今日未能於 09:00 開盤前完成早報發送，已停止補送盤前分析，避免誤用盤中或盤後資料。\n"
        "請以最新行情及原有投資紀律為準。"
    )


def _post_line(token: str, user_id: str, text: str, retry_key: str) -> tuple[int, bool]:
    """Return status code and whether LINE reports that this retry key was already accepted.

    HTTP 409 只有在含 x-line-accepted-request-id 時才確認為先前已受理。
    不回傳 response body，以免日誌洩漏私人資訊。
    """
    payload = json.dumps(
        {"to": user_id, "messages": [{"type": "text", "text": text}]},
        ensure_ascii=False,
    ).encode("utf-8")
    req = Request(
        LINE_PUSH_URL,
        data=payload,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {token}",
            "X-Line-Retry-Key": retry_key,
        },
        method="POST",
    )
    try:
        with urlopen(req, timeout=15) as response:
            return response.status, bool(response.headers.get("x-line-accepted-request-id"))
    except HTTPError as exc:
        return exc.code, bool(exc.headers and exc.headers.get("x-line-accepted-request-id"))
    except (URLError, TimeoutError, OSError):
        # 回應可能遺失，但 LINE 已受理。下一次一定沿用相同 retry key。
        return 0, False


def run_delivery(
    *,
    token: str,
    user_id: str,
    build_message: Callable[[], str],
    expected_day: date | None = None,
    now_fn: Callable[[], datetime] = local_now,
    post: Callable[[str, str, str, str], tuple[int, bool]] = _post_line,
    sleep: Callable[[float], None] = time.sleep,
) -> tuple[bool, str]:
    """只回傳可公開記錄的狀態；所有網路重試共用同一 LINE retry key。

    先驗證日期與時段，再產生分析；送出前再次檢查時段。
    09:00 起送延遲通知而非盤前報表。若今日先前已成功受理，
    LINE 會回 409 + accepted request ID，因此不會再寄送警示。
    """
    start = now_fn().astimezone(TZ_TAIPEI)
    day = start.date()
    if expected_day is not None and day != expected_day:
        return True, "SKIPPED_STALE_RUN_DATE"
    mode = window(start)
    if mode.startswith("skip_"):
        return True, mode.upper()
    if not token or not user_id:
        return False, "FAILED_MISSING_LINE_CONFIGURATION"

    try:
        message = build_message() if mode == "briefing" else late_notice(day)
    except Exception:
        # 禁止將上游錯誤內容、完整報表或持股輸出至公開 Actions 日誌。
        return False, "FAILED_BRIEFING_GENERATION"

    retry_key = daily_retry_key(day, user_id)
    for i in range(3):
        now = now_fn().astimezone(TZ_TAIPEI)
        if now.date() != day:
            return False, "ABORTED_DATE_CHANGED"
        if window(now) == "late_notice" and mode == "briefing":
            # 生成/重試耗時跨過開盤時間：不再傳送盤前掛單參考。
            mode = "late_notice"
            message = late_notice(day)
        code, accepted = post(token, user_id, message, retry_key)
        if code == 200:
            return True, "LINE_ACCEPTED_BRIEFING" if mode == "briefing" else "LINE_ACCEPTED_LATE_NOTICE"
        if code == 409 and accepted:
            return True, "LINE_ALREADY_ACCEPTED_TODAY"
        if code not in (0, 408, 429, 500, 502, 503, 504):
            return False, f"FAILED_LINE_HTTP_{code}"
        if i < 2:
            sleep(2 ** (i + 1))
    return False, "FAILED_LINE_TRANSIENT_RETRY_EXHAUSTED"
