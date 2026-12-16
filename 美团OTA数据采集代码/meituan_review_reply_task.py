from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from playwright.sync_api import sync_playwright

from meituan_config import BIZ_ACCOUNT_ID, PARTNER_ID, POI_ID, USER_AGENT

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ota_mysql_writer import connect_mysql
from meituan_pending_reviews import PENDING_TABLE, collect_channel
from meituan_review_detail_data import ReviewListReader
from pending_review_store import channel_lock, table_exists
from meituan_page_capture import browser_profile_lock, page_access_issue, profile_path


TASK_TABLE = "ota_review_reply_task"
REVIEW_TABLE = "meituan_ota_review_detail"
COMMENT_PAGE_URL = "https://me.meituan.com/ebooking/merchant/comment-manage-react"
REPLY_URL = "https://me.meituan.com/api/gw/v1/base/comments/{comment_id}/replyInfo"
COMMENT_LIST_URL = "https://me.meituan.com/api/gw/v1/base/comments/queryGeneralCommentInfo"
CHANNEL_PLATFORMS = {"meituan": 1, "dianping": 0}


def claim_tasks(hotel_id: str, limit: int, task_id: int | None) -> list[dict[str, Any]]:
    connection = connect_mysql(autocommit=True)
    try:
        with connection.cursor() as cursor:
            channels = tuple(CHANNEL_PLATFORMS)
            marks = ", ".join(["%s"] * len(channels))
            conditions = ["hotel_id=%s", "platform='meituan'", f"channel_source IN ({marks})", "status='pending'"]
            values: list[Any] = [hotel_id, *channels]
            if task_id is not None:
                conditions.append("id=%s")
                values.append(task_id)
            cursor.execute(
                f"SELECT id, review_id, reply_content, channel_source FROM `{TASK_TABLE}` "
                f"WHERE {' AND '.join(conditions)} ORDER BY id LIMIT %s",
                [*values, limit],
            )
            candidates = cursor.fetchall()
            claimed: list[dict[str, Any]] = []
            for item_id, review_id, reply_content, channel_source in candidates:
                cursor.execute(
                    f"UPDATE `{TASK_TABLE}` SET status='processing', error_message=NULL "
                    "WHERE id=%s AND status='pending'",
                    (item_id,),
                )
                if cursor.rowcount:
                    claimed.append({
                        "id": item_id, "review_id": str(review_id), "reply_content": str(reply_content),
                        "channel_source": str(channel_source),
                    })
        return claimed
    finally:
        connection.close()


def review_reply_state(hotel_id: str, review_id: str, channel_source: str) -> bool | None:
    connection = connect_mysql()
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                f"SELECT is_replied FROM `{REVIEW_TABLE}` "
                "WHERE hotel_id=%s AND channel_source IN (%s, %s) AND review_id=%s LIMIT 1",
                (hotel_id, channel_source, "美团" if channel_source == "meituan" else "大众点评", review_id),
            )
            result = cursor.fetchone()
            if result is None and table_exists(cursor, PENDING_TABLE):
                cursor.execute(f"SELECT 0 FROM `{PENDING_TABLE}` WHERE hotel_id=%s AND platform_scope=%s "
                               "AND review_id=%s AND poi_id=%s", (hotel_id, channel_source, review_id, POI_ID))
                result = cursor.fetchone()
        return None if result is None else bool(result[0])
    finally:
        connection.close()


def fail_task(task_id: int, error: str) -> None:
    with connect_mysql(autocommit=True) as db, db.cursor() as cursor:
        cursor.execute(f"UPDATE `{TASK_TABLE}` SET status='failed', error_message=%s WHERE id=%s",
                       (error[:500], task_id))


def release_claimed_tasks(task_ids: list[int]) -> None:
    """Return tasks claimed in this run back to pending when browser lock is busy before any platform request."""
    if not task_ids:
        return
    marks = ", ".join(["%s"] * len(task_ids))
    with connect_mysql(autocommit=True) as db, db.cursor() as cursor:
        cursor.execute(
            f"UPDATE `{TASK_TABLE}` SET status='pending', error_message=NULL "
            f"WHERE id IN ({marks}) AND status='processing'",
            tuple(task_ids),
        )


def complete_task(hotel_id, task, *, newly_replied):
    channel = task["channel_source"]
    with connect_mysql(autocommit=True) as db, db.cursor() as cursor:
        with channel_lock(cursor, hotel_id, channel, timeout=30) as locked:
            if not locked:
                raise RuntimeError("美团待回复快照正在更新")
            db.begin()
            try:
                if newly_replied:
                    cursor.execute(
                        f"UPDATE `{REVIEW_TABLE}` SET is_replied=1, merchant_reply_content=%s, "
                        "merchant_reply_time=NOW() WHERE hotel_id=%s AND channel_source IN (%s,%s) AND review_id=%s",
                        (task["reply_content"], hotel_id, channel, "美团" if channel == "meituan" else "大众点评",
                         task["review_id"]),
                    )
                cursor.execute(f"UPDATE `{TASK_TABLE}` SET status='success', error_message=NULL, "
                               "replied_at=NOW() WHERE id=%s", (task["id"],))
                if table_exists(cursor, PENDING_TABLE):
                    cursor.execute(f"DELETE FROM `{PENDING_TABLE}` WHERE hotel_id=%s AND platform_scope=%s "
                                   "AND review_id=%s AND poi_id=%s", (hotel_id, channel, task["review_id"], POI_ID))
                db.commit()
            except Exception:
                db.rollback()
                raise


def fail_interrupted_tasks(hotel_id: str) -> None:
    """Do not silently retry an attempt whose platform result is unknown."""
    connection = connect_mysql(autocommit=True)
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                f"UPDATE `{TASK_TABLE}` SET status='failed', "
                "error_message='Previous reply attempt was interrupted before platform confirmation' "
                "WHERE hotel_id=%s AND platform='meituan' AND channel_source IN ('meituan', 'dianping') "
                "AND status='processing'",
                (hotel_id,),
            )
    finally:
        connection.close()


class ReplyClient:
    def __init__(self) -> None:
        self.lock = browser_profile_lock()
        self.lock.__enter__()
        self.playwright = sync_playwright().start()
        try:
            self.context = self.playwright.chromium.launch_persistent_context(
                str(profile_path()), channel="msedge", headless=True,
                user_agent=USER_AGENT, viewport={"width": 1440, "height": 1000},
            )
            self.page = self.context.pages[0] if self.context.pages else self.context.new_page()
            with self.page.expect_response(
                lambda response: COMMENT_LIST_URL in response.url and "replyType=0" in response.url,
                timeout=45_000,
            ):
                self.page.goto(COMMENT_PAGE_URL, wait_until="domcontentloaded", timeout=60_000)
            self.page.wait_for_timeout(1000)
            if issue := page_access_issue(self.page):
                raise RuntimeError(f"Meituan review page requires manual action: {issue}")
        except Exception:
            self.close()
            raise

    def reply(self, review_id: str, content: str, review_platform: int) -> None:
        if not review_id.isdigit():
            raise ValueError("review_id must be numeric for Meituan replies")
        if not content.strip():
            raise ValueError("reply_content is empty")
        query = urlencode({"yodaReady": "h5", "csecplatform": 4, "csecversion": "4.2.4"})
        url = f"{REPLY_URL.format(comment_id=review_id)}?{query}"
        payload = {
            "commentId": int(review_id),
            "id": int(review_id),
            "platform": review_platform,
            "poiId": POI_ID,
            "reply": content.strip(),
            "replyId": 0,
            "userId": None,
            "bizAccountId": int(BIZ_ACCOUNT_ID),
        }
        result = self.page.evaluate(
            """async ({url, payload}) => {
                const response = await fetch(url, {
                    method: "POST",
                    credentials: "include",
                    headers: {
                        "Content-Type": "application/json",
                        "X-Requested-With": "XMLHttpRequest",
                        "Request-Page-Source": "ME"
                    },
                    body: JSON.stringify(payload)
                });
                const body = await response.json().catch(() => ({}));
                return {status: response.status, body};
            }""",
            {"url": url, "payload": payload},
        )
        code = result["body"].get("code")
        if not 200 <= result["status"] < 300 or type(code) is not int or code not in (0, 10000):
            message = result["body"].get("msg") or result["body"].get("message") or f"HTTP {result['status']}"
            raise RuntimeError(f"Meituan reply failed: code={code}, message={message}")

    def close(self) -> None:
        for name in ("context", "playwright"):
            resource = getattr(self, name, None)
            if resource:
                try:
                    resource.close() if name != "playwright" else resource.stop()
                except Exception:
                    pass
        lock = getattr(self, "lock", None)
        if lock:
            try:
                lock.__exit__(None, None, None)
            except Exception:
                pass
            self.lock = None


def run(hotel_id: str, limit: int, task_id: int | None) -> int:
    if not hotel_id or not POI_ID or not BIZ_ACCOUNT_ID:
        raise RuntimeError("HOTEL_ID, MEITUAN_POI_ID and MEITUAN_BIZ_ACCOUNT_ID are required")
    fail_interrupted_tasks(hotel_id)
    tasks = claim_tasks(hotel_id, limit, task_id)
    if not tasks:
        print("No pending Meituan review reply tasks")
        return 0

    client: ReplyClient | None = None
    failed = 0
    try:
        try:
            client = ReplyClient()
        except Exception as exc:
            if "browser profile is busy" in str(exc).lower():
                release_claimed_tasks([task["id"] for task in tasks])
                print(f"Meituan browser profile is busy; released {len(tasks)} task(s) back to pending: {exc}")
                return 1
            reason = f"初始化美团评价页：{exc}"
            for task in tasks:
                fail_task(task["id"], reason)
                print(f"Reply task {task['id']} failed: {reason}")
            return 1
        pending_by_channel = {}
        channel_errors = {}
        for channel in dict.fromkeys(task["channel_source"] for task in tasks):
            try:
                reader = ReviewListReader(client.page, COMMENT_LIST_URL, CHANNEL_PLATFORMS[channel])
                label = "美团" if channel == "meituan" else "大众点评"
                pending_by_channel[channel] = {row[0] for row in collect_channel(reader, label, channel)}
            except Exception as exc:
                channel_errors[channel] = str(exc)
        for task in tasks:
            stage = "提交前查询"
            try:
                channel_source = task["channel_source"]
                if channel_source in channel_errors:
                    raise RuntimeError(channel_errors[channel_source])
                review_platform = CHANNEL_PLATFORMS.get(channel_source)
                if review_platform is None:
                    raise RuntimeError(f"Unsupported Meituan review channel: {channel_source}")
                local_state = review_reply_state(hotel_id, task["review_id"], channel_source)
                if local_state is None:
                    raise RuntimeError("Review was not found in the collected Meituan review table")
                if task["review_id"] not in pending_by_channel[channel_source]:
                    if not local_state:
                        raise RuntimeError("平台待回复列表中未找到该评论，本地明细也未确认已回复")
                    complete_task(hotel_id, task, newly_replied=False)
                    print(f"Reply task {task['id']} already completed")
                    continue
                stage = "提交回复"
                client.reply(task["review_id"], task["reply_content"], review_platform)
                stage = "同步数据库"
                complete_task(hotel_id, task, newly_replied=True)
                print(f"Reply task {task['id']} completed")
            except Exception as exc:
                failed += 1
                fail_task(task["id"], f"{stage}：{exc}")
                print(f"Reply task {task['id']} failed: {stage}：{exc}")
    finally:
        if client:
            client.close()
    return 1 if failed else 0


def main() -> int:
    from update_guard import ensure_not_updating
    ensure_not_updating()
    parser = argparse.ArgumentParser(description="Process pending Meituan review reply tasks.")
    parser.add_argument("--hotel-id", default=os.environ.get("HOTEL_ID", ""))
    parser.add_argument("--max-tasks", type=int, default=10)
    parser.add_argument("--task-id", type=int)
    args = parser.parse_args()
    return run(args.hotel_id.strip(), max(1, args.max_tasks), args.task_id)


if __name__ == "__main__":
    raise SystemExit(main())
