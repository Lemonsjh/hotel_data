from __future__ import annotations

import os
import json
import hashlib
import re
import time
from contextlib import contextmanager
from http.cookies import SimpleCookie
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from playwright.sync_api import TimeoutError as PlaywrightTimeoutError, sync_playwright

from meituan_login_detection import check_main_login_url


_LOCK_DEPTH = 0


def profile_path() -> Path:
    base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    return base / "HotelAgent" / "browser_profiles" / "meituan"


def process_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
        kernel32.OpenProcess.restype = ctypes.c_void_p
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        handle = kernel32.OpenProcess(0x1000, False, pid)
        if handle:
            kernel32.CloseHandle(handle)
            return True
        return ctypes.get_last_error() != 87  # 无权访问时保守地视为进程仍存在。
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


@contextmanager
def browser_profile_lock(timeout_seconds: int = 120) -> Any:
    global _LOCK_DEPTH
    if _LOCK_DEPTH:
        _LOCK_DEPTH += 1
        try:
            yield
        finally:
            _LOCK_DEPTH -= 1
        return

    path = profile_path() / ".capture.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + timeout_seconds
    while True:
        try:
            descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(descriptor, str(os.getpid()).encode())
            break
        except FileExistsError:
            try:
                owner = int(path.read_text(encoding="ascii").strip() or "0")
                if owner > 0 and not process_alive(owner):
                    try:
                        path.unlink(missing_ok=True)
                    except PermissionError:
                        pass  # Windows 文件句柄尚未释放，继续等待。
                    else:
                        continue
            except FileNotFoundError:
                continue
            except (ValueError, OSError):
                pass  # 创建方可能尚未写入 PID，等待其完成。
            if time.monotonic() >= deadline:
                raise RuntimeError("Meituan browser profile is busy; retry after the active task finishes")
            time.sleep(1)
    try:
        _LOCK_DEPTH = 1
        yield
    finally:
        _LOCK_DEPTH = 0
        os.close(descriptor)
        path.unlink(missing_ok=True)


def cookie_entries(cookie_header: str, url: str) -> list[dict[str, str]]:
    parsed = SimpleCookie()
    parsed.load(cookie_header)
    return [
        {"name": name, "value": value.value, "url": url}
        for name, value in parsed.items()
    ]


def session_fingerprint(me_cookie: str, eb_cookie: str) -> str:
    return hashlib.sha256((me_cookie + "\n" + eb_cookie).encode()).hexdigest()


def save_login_session(context: Any, me_cookie: str, eb_cookie: str) -> None:
    path = profile_path() / "collector_session.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps({
        "fingerprint": session_fingerprint(me_cookie, eb_cookie),
        "storage_state": context.storage_state(),
    }, ensure_ascii=False), encoding="utf-8")
    os.replace(temporary, path)


def load_login_session(me_cookie: str, eb_cookie: str) -> dict[str, Any] | None:
    """Only reuse helper state belonging to the currently configured ME/EB session."""
    if not me_cookie or not eb_cookie:
        return None
    try:
        data = json.loads((profile_path() / "collector_session.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if isinstance(data, dict) and data.get("fingerprint") == session_fingerprint(me_cookie, eb_cookie):
        state = data.get("storage_state")
        if isinstance(state, dict) and isinstance(state.get("cookies"), list):
            return state
    return None


def page_access_issue(page: Any) -> str:
    """Return a human-actionable reason when a page is blocked before data can load."""
    if any(token in page.url.lower() for token in ("/login", "verify", "captcha")):
        return "登录会话无效或需要安全验证"
    texts = []
    for frame in page.frames:
        try:
            texts.append(frame.locator("body").inner_text(timeout=500))
        except Exception:
            continue
    body = "\n".join(texts)
    for marker in ("当前操作异常", "安全验证", "请完成验证", "请重新登录", "暂无权限", "无权限访问"):
        if marker in body:
            return marker
    return ""


def open_dianping_review_tab(page: Any) -> None:
    tab = page.get_by_text("点评评价", exact=True)
    masks = page.locator(".mtd-prime-modal-mask:visible")
    mask = masks.last
    check_main_login_url(page.url)
    for timeout in (5000, 40000):
        if mask.is_visible():
            break
        try:
            tab.click(timeout=timeout)
            return
        except PlaywrightTimeoutError:
            check_main_login_url(page.url)
            if timeout == 40000 and not mask.is_visible():
                raise

    dialog = page.locator(".mtd-prime-modal-wrapper").filter(has=masks).last
    body = dialog.inner_text(timeout=2000)
    if dialog.locator('iframe:visible, input[type="password"]:visible').count() or any(word in body for word in (
        "登录", "验证", "滑块", "授权", "协议", "权限", "操作异常", "访问过于频繁",
    )):
        raise RuntimeError("美团评价页弹窗需要人工处理，请在 Edge 中查看弹窗提示")

    close = dialog.locator(".mtd-prime-modal-close:visible, .mtd-prime-modal-close-btn:visible")
    if close.count() == 0:
        close = dialog.get_by_role("button", name=re.compile(r"^(关闭|我知道了|稍后再说|Close)$"))
    if close.count() != 1:
        raise RuntimeError("美团评价页弹窗挡住点评评价，未找到唯一的关闭按钮")
    try:
        close.click(timeout=3000)
        tab.click(timeout=7000)
    except PlaywrightTimeoutError:
        check_main_login_url(page.url)
        if mask.is_visible():
            raise RuntimeError("美团评价页弹窗仍遮挡点评评价，请在 Edge 中查看弹窗提示") from None
        raise


@contextmanager
def capture_page(cookies_by_url):
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, chromium_sandbox=True)
        context = browser.new_context(locale="zh-CN")
        cookies = [
            cookie
            for url, header in (cookies_by_url or {}).items()
            for cookie in cookie_entries(header, url)
        ]
        if cookies:
            context.add_cookies(cookies)
        page = context.pages[0] if context.pages else context.new_page()
        try:
            yield page
        finally:
            context.close()
            browser.close()


def capture_json_responses(
    page_url: str,
    endpoints: dict[str, str],
    timeout_seconds: int = 45,
    cookies_by_url: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Open a stable Meituan page and collect its own JSON responses by path."""
    captured: dict[str, Any] = {}
    with capture_page(cookies_by_url) as page:

        def on_response(response: Any) -> None:
            if response.status != 200:
                return
            path = urlparse(response.url).path
            for name, endpoint in endpoints.items():
                if path.endswith(endpoint):
                    captured[name] = response

        page.on("response", on_response)
        try:
            page.goto(page_url, wait_until="domcontentloaded", timeout=60_000)
            for _ in range(timeout_seconds * 2):
                if len(captured) == len(endpoints):
                    break
                page.wait_for_timeout(500)
            missing = sorted(set(endpoints) - set(captured))
            if missing:
                raise RuntimeError(f"Page did not return expected responses: {', '.join(missing)}")
            return {name: response.json() for name, response in captured.items()}
        finally:
            page.remove_listener("response", on_response)


def capture_json_response_with_payload(
    page_url: str,
    endpoint: str,
    payload_updates: dict[str, Any],
    cookies_by_url: dict[str, str] | None = None,
) -> Any:
    """Replace the JSON body of a page-owned request and return its response."""
    responses: list[Any] = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, chromium_sandbox=True)
        context = browser.new_context(locale="zh-CN")
        cookies = [
            cookie
            for url, header in (cookies_by_url or {}).items()
            for cookie in cookie_entries(header, url)
        ]
        if cookies:
            context.add_cookies(cookies)
        page = context.pages[0] if context.pages else context.new_page()

        def update_request(route: Any) -> None:
            payload = json.loads(route.request.post_data or "{}")
            payload.update(payload_updates)
            route.continue_(post_data=json.dumps(payload, ensure_ascii=False))

        def on_response(response: Any) -> None:
            if response.status == 200 and urlparse(response.url).path.endswith(endpoint):
                responses.append(response)

        context.route(f"**{endpoint}*", update_request)
        page.on("response", on_response)
        try:
            page.goto(page_url, wait_until="domcontentloaded", timeout=60_000)
            for _ in range(90):
                if responses:
                    break
                page.wait_for_timeout(500)
            if not responses:
                raise RuntimeError(f"Page did not return expected response: {endpoint}")
            return responses[-1].json()
        finally:
            page.remove_listener("response", on_response)
            context.unroute(f"**{endpoint}*", update_request)
            context.close()
            browser.close()
