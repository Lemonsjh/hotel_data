from __future__ import annotations

import argparse
import ctypes
import os
import subprocess
import sys
import time
from contextlib import nullcontext
from datetime import datetime
from pathlib import Path
from typing import Any

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import sync_playwright

import runner
from ota_login_alerts import record_verified_login
from login_diagnostics import LoginDiagnostics
from promotion_login_cookie import watch_promotion_cookie
from hotel_name_probe import probe as probe_hotel
from xuanzhu_pms import xuanzhu_login
from zhuzher_pms import manual_login as zhuzher_login


MEITUAN_CODE_DIR = runner.PROJECT_ROOT / "美团OTA数据采集代码"
if str(MEITUAN_CODE_DIR) not in sys.path:
    sys.path.insert(0, str(MEITUAN_CODE_DIR))
from meituan_page_capture import browser_profile_lock, save_login_session


PLATFORMS = {
    "meituan": {
        "label": "美团",
        "url": "https://me.meituan.com/ebooking/merchant/comment-manage-react",
        "login_url": "https://me.meituan.com/login/index.html",
        # 旧的 /ebooking/hotel/dataCenter 已下线，会显示 404。
        # 工作台入口会根据当前账号跳转到可用的 EB 页面。
        "eb_url": "https://eb.meituan.com/ebooking/new-workbench/index.html",
    },
    "ctrip": {
        "label": "携程",
        "url": "https://ebooking.ctrip.com/home/mainland",
    },
    "bypms": {
        "label": "宝寓 PMS",
        "url": "https://www.bypms.cn/console/state/",
        "protected_url_prefix": "https://www.bypms.cn/console/state/",
    },
    "meituan_pms": {
        "label": "美团 PMS",
        "url": "https://pms.meituan.com/#qk-reception-prediction",
    },
    "xuanzhu": {
        "label": "选住 PMS",
        "url": xuanzhu_login.HOME_URL,
        "login_url": xuanzhu_login.LOGIN_URL,
        "protected_url_prefix": xuanzhu_login.HOME_URL,
    },
    "zhuzher": {
        "label": "住哲云 PMS",
        "url": zhuzher_login.HOME_URL,
        "login_url": zhuzher_login.LOGIN_URL,
    },
}
STATE_DIR = runner.ROOT / "state"
KERNEL32 = None
if os.name == "nt":
    KERNEL32 = ctypes.WinDLL("kernel32", use_last_error=True)
    KERNEL32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
    KERNEL32.OpenProcess.restype = ctypes.c_void_p
    KERNEL32.CloseHandle.argtypes = [ctypes.c_void_p]


class LoginCancelled(RuntimeError):
    pass


def now_text() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def status_path(platform: str) -> Path:
    return STATE_DIR / f"platform_login_{platform}.json"


def stop_path(platform: str) -> Path:
    return STATE_DIR / f"platform_login_{platform}.stop"


def profile_path(platform: str) -> Path:
    local = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    return local / "HotelAgent" / "browser_profiles" / platform


def require_platform(platform: str) -> dict[str, str]:
    if platform not in PLATFORMS:
        raise ValueError(f"不支持的平台：{platform}")
    return PLATFORMS[platform]


def open_local_edge() -> None:
    """Open Meituan in the user's normal Edge session for manual authentication."""
    try:
        os.startfile("microsoft-edge:" + PLATFORMS["meituan"]["url"])
    except OSError as exc:
        raise RuntimeError("无法打开本机 Edge，请确认已安装且能正常启动。") from exc


def read_status(platform: str) -> dict[str, Any]:
    require_platform(platform)
    return runner.load_json(
        status_path(platform),
        {"platform": platform, "status": "never", "message": "尚未使用登录助手"},
    )


def write_status(platform: str, status: str, message: str, **fields: Any) -> None:
    data = read_status(platform)
    data.update(
        platform=platform,
        status=status,
        message=message,
        updated_at=now_text(),
        **fields,
    )
    runner.save_json(status_path(platform), data)


def process_alive(pid: Any) -> bool:
    if KERNEL32 is None:
        return False
    try:
        handle = KERNEL32.OpenProcess(0x1000, 0, int(pid))
    except (TypeError, ValueError):
        return False
    if not handle:
        return False
    KERNEL32.CloseHandle(handle)
    return True


def login_process_alive(pid: Any) -> bool:
    if not process_alive(pid):
        return False
    try:
        process_id = int(pid)
    except (TypeError, ValueError):
        return False
    command = (
        "[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new(); "
        f"(Get-CimInstance Win32_Process -Filter 'ProcessId={process_id}').CommandLine"
    )
    completed = subprocess.run(
        ["powershell", "-NoProfile", "-Command", command],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        timeout=10,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    return str(Path(__file__).resolve()).lower() in completed.stdout.lower()


def stop_login_process(pid: Any) -> None:
    """Stop only the login-helper process and its dedicated Edge child processes."""
    if not login_process_alive(pid):
        return
    subprocess.run(
        ["taskkill", "/PID", str(pid), "/T", "/F"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
        timeout=10,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def profile_edge_root_pids(platform: str) -> list[int]:
    """Return only root Edge processes using this platform's dedicated profile."""
    command = """
$ErrorActionPreference = 'Stop'
$agentProfile = $env:HOTEL_AGENT_LOGIN_PROFILE
if ([string]::IsNullOrWhiteSpace($agentProfile)) { exit 1 }
$agentEscaped = [regex]::Escape($agentProfile)
$agentPattern = '(?:^|\\s)"?--user-data-dir="?' + $agentEscaped + '"?(?:\\s|$)'
Get-CimInstance Win32_Process -Filter \"Name='msedge.exe'\" |
  Where-Object { ($_.CommandLine -and
    $_.CommandLine -notmatch '(?:^|\\s)"?--type=' -and
    $_.CommandLine -match $agentPattern) } |
  ForEach-Object { $_.ProcessId }
"""
    try:
        completed = subprocess.run(
            ["powershell", "-NoProfile", "-Command", command],
            env={**os.environ, "HOTEL_AGENT_LOGIN_PROFILE": str(profile_path(platform))},
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            timeout=10,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    if completed.returncode:
        return []
    return [int(value) for value in completed.stdout.split() if value.isdigit()]


def stop_profile_edge_processes(platform: str) -> None:
    """Close orphaned Edge trees for the platform-specific login profile only."""
    for pid in profile_edge_root_pids(platform):
        subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
            timeout=10,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )


def cancel(platform: str) -> bool:
    info = require_platform(platform)
    pid = read_status(platform).get("pid")
    if login_process_alive(pid):
        stop_path(platform).parent.mkdir(parents=True, exist_ok=True)
        stop_path(platform).write_text(now_text(), encoding="utf-8")
        for _ in range(20):
            if not login_process_alive(pid):
                break
            time.sleep(0.25)
        if login_process_alive(pid):
            stop_login_process(pid)
            for _ in range(20):
                if not login_process_alive(pid):
                    break
                time.sleep(0.25)
    if login_process_alive(pid):
        write_status(platform, "failed", f"无法关闭{info['label']}登录助手", pid=pid)
        return False
    stop_profile_edge_processes(platform)
    stop_path(platform).unlink(missing_ok=True)
    write_status(platform, "cancelled", f"{info['label']}登录助手已关闭", pid=0)
    return True


def start(platform: str, settings: dict[str, Any], switch_account: bool = False) -> int:
    info = require_platform(platform)
    old = read_status(platform)
    old_pid = old.get("pid")
    if login_process_alive(old_pid):
        if platform == "meituan" and not switch_account:
            return int(old_pid)
        if not cancel(platform):
            raise RuntimeError(f"无法结束旧的{info['label']}登录助手，请在任务管理器中结束该进程后重试")
    else:
        stop_profile_edge_processes(platform)

    stop_path(platform).unlink(missing_ok=True)
    write_status(platform, "starting", f"正在打开{info['label']}登录窗口", pid=0)
    command = [str(runner.python_path(settings)), str(Path(__file__).resolve()), platform]
    if switch_account:
        command.append("--switch-account")
    try:
        process = subprocess.Popen(
            command,
            cwd=str(runner.ROOT),
            env=runner.build_env(settings),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except Exception as exc:
        write_status(platform, "failed", f"登录窗口启动失败：{exc}", pid=0)
        raise
    write_status(platform, "starting", f"正在打开{info['label']}登录窗口", pid=process.pid)
    return process.pid


def cookie_names(context: Any) -> set[str]:
    return {str(item.get("name") or "") for item in context.cookies()}


def cookie_header(context: Any, url: str) -> str:
    selected: dict[str, str] = {}
    cookies = sorted(context.cookies([url]), key=lambda item: len(str(item.get("domain") or "")))
    for item in cookies:
        name = str(item.get("name") or "").strip()
        value = str(item.get("value") or "")
        if name:
            selected[name] = value
    return "; ".join(f"{name}={value}" for name, value in sorted(selected.items()))


def wait_for_auth(context: Any, platform: str, required: set[str], message: str) -> Any:
    write_status(platform, "waiting", message)
    browser = context.browser
    while browser and browser.is_connected():
        if stop_path(platform).exists():
            raise LoginCancelled("登录已取消")
        try:
            pages = context.pages
            if required.issubset(cookie_names(context)) and pages:
                active_page = pages[-1]
                if platform == "zhuzher" and zhuzher_login.at_front_desk(active_page):
                    return active_page
                active_url = active_page.url.lower()
                expected_url = str(PLATFORMS[platform].get("protected_url_prefix") or "").lower()
                if platform == "xuanzhu":
                    home = next((page for page in reversed(pages) if page.url.lower().startswith(expected_url)), None)
                    if home is not None:
                        return home
                if expected_url and active_url.startswith(expected_url):
                    return active_page
                if required and "login" not in active_url and "passport" not in active_url:
                    return active_page
            time.sleep(0.5)
        except PlaywrightError:
            time.sleep(0.5)
    raise LoginCancelled("登录窗口已关闭")


def navigate(page: Any, url: str) -> None:
    response = page.goto(url, wait_until="domcontentloaded", timeout=60000)
    if response is not None and response.status >= 400:
        raise RuntimeError(f"登录页面访问失败：HTTP {response.status} {url}")


def validate_protected_page(page: Any, platform: str) -> None:
    page.wait_for_timeout(1200)
    current_url = page.url.lower()
    blocked_url_marks = ("login", "passport", "captcha", "challenge", "verify")
    body = page.locator("body").inner_text(timeout=10000)[:6000]
    blocked_texts = (
        "\u8bf7\u5148\u767b\u5f55",
        "\u5b89\u5168\u9a8c\u8bc1",
        "\u8bbf\u95ee\u9a8c\u8bc1",
        "\u5f53\u524d\u64cd\u4f5c\u5f02\u5e38",
        "\u8bf7\u5b8c\u6210\u9a8c\u8bc1",
    )
    if any(mark in current_url for mark in blocked_url_marks) or any(text in body for text in blocked_texts):
        raise RuntimeError(f"{PLATFORMS[platform]['label']}\u767b\u5f55\u672a\u901a\u8fc7\u53d7\u4fdd\u62a4\u9875\u9762\u9a8c\u8bc1")


def refresh_hotel_settings(platform: str) -> dict[str, Any]:
    settings = runner.load_settings()
    section = settings.setdefault(platform, {})
    if platform == "meituan":
        result = probe_hotel(
            platform,
            str(section.get("me_cookie") or ""),
            str(section.get("eb_cookie") or ""),
        )
        mapping = {
            "poi_id": "poi_id",
            "partner_id": "partner_id",
            "biz_account_id": "biz_account_id",
            "review_detail_url": "review_detail_url",
        }
        missing = [source for source in mapping.values() if not str(result.get(source) or "").strip()]
        if not result.get("ok") or missing:
            return {"ok": False, "error": result.get("error") or "\u9152\u5e97\u53c2\u6570\u4e0d\u5b8c\u6574"}
        updates = {target: str(result[source]).strip() for target, source in mapping.items()}
        hotel_name = str(result.get("hotel_name") or "").strip()
        if hotel_name:
            updates["hotel_name"] = hotel_name
    elif platform == "ctrip":
        result = probe_hotel(platform, str(section.get("cookie") or ""))
        hotel_name = str(result.get("hotel_name") or "").strip()
        if not result.get("ok") or not hotel_name:
            return {"ok": False, "error": result.get("error") or "\u672a\u8bc6\u522b\u5230\u9152\u5e97\u540d"}
        updates = {"hotel_name": hotel_name}
    else:
        return {"ok": True, "hotel_name": str(section.get("hotel_name") or "").strip()}

    section.update(updates)
    runner.save_json(runner.CONFIG_PATH, settings)
    return {"ok": True, "hotel_name": str(updates.get("hotel_name") or "")}


def initial_login_page(context: Any, platform: str) -> Any:
    """携程和住哲云不使用浏览器恢复的其他标签页判断登录成功。"""
    pages = list(context.pages)
    page = pages[0] if pages else context.new_page()
    if platform not in {"ctrip", "zhuzher"}:
        return page
    for stale_page in pages[1:]:
        try:
            stale_page.close(run_before_unload=False)
        except PlaywrightError:
            pass
    return page


def initial_login_url(platform: str, had_session: bool) -> str:
    info = PLATFORMS[platform]
    return info.get("login_url", info["url"]) if not had_session else info["url"]


def save_cookies(platform: str, context: Any, *, identity: dict[str, str] | None = None,
                 verified_cookie: str | None = None) -> int:
    settings = runner.load_settings()
    section = settings.setdefault(platform, {})
    if platform == "meituan":
        section["me_cookie"] = cookie_header(context, PLATFORMS[platform]["url"])
        section["eb_cookie"] = cookie_header(context, PLATFORMS[platform]["eb_url"])
        count = len(cookie_names(context))
    else:
        section["cookie"] = cookie_header(context, PLATFORMS[platform]["url"])
        count = len(cookie_names(context))
    if platform == "zhuzher":
        if not section["cookie"]:
            raise RuntimeError("住哲云房态首页未返回登录会话，请重新登录")
        if verified_cookie != section["cookie"] or not identity:
            raise RuntimeError("住哲云登录会话已变化，请重新确认门店")
        if section.get("hotel_code") != identity["hotel_code"]:
            section.pop("report_cookie", None)
    if identity is not None:
        if not section["cookie"]:
            raise RuntimeError("选住单店后台未返回有效登录会话")
        section.update(identity)
    if platform == "meituan":
        save_login_session(context, section["me_cookie"], section["eb_cookie"])
    runner.save_json(runner.CONFIG_PATH, settings)
    record_verified_login(settings, platform)
    return count


def show_success(context: Any, platform: str, count: int) -> None:
    label = PLATFORMS[platform]["label"]
    text = f"{label}登录成功：已保存 {count} 个 Cookie；关闭窗口即可"
    for _ in range(10):
        try:
            pages = context.pages
            if pages:
                pages[-1].evaluate(
                    """text => {
                      const old = document.getElementById('hotel-agent-login-status');
                      if (old) old.remove();
                      const box = document.createElement('div');
                      box.id = 'hotel-agent-login-status';
                      box.textContent = text;
                      Object.assign(box.style, {
                        position:'fixed', top:'0', left:'0', right:'0', zIndex:'2147483647',
                        padding:'14px', background:'#087f5b', color:'#fff',
                        fontSize:'16px', fontWeight:'700', textAlign:'center'
                      });
                      document.body.appendChild(box);
                    }""",
                    text,
                )
                return
        except PlaywrightError:
            pass
        time.sleep(0.5)


def keep_open(context: Any, platform: str) -> None:
    browser = context.browser
    while browser and browser.is_connected() and not stop_path(platform).exists():
        pages = context.pages
        if not pages:
            break  # 最后一个窗口已关闭；连接标记可能尚未更新，不能继续空等。
        try:
            pages[-1].wait_for_timeout(500)
        except PlaywrightError:
            pass


def run(platform: str, switch_account: bool = False) -> int:
    if platform == "meituan_pms":
        if str(runner.PROJECT_ROOT) not in sys.path:
            sys.path.insert(0, str(runner.PROJECT_ROOT))
        from meituan_pms.manual_login import run as run_manual_login
        return run_manual_login(switch_account, api=sys.modules[__name__])
    info = require_platform(platform)
    stop_path(platform).unlink(missing_ok=True)
    refresh_identity = False
    diagnostic = LoginDiagnostics(runner.LOG_DIR, enabled=platform == "meituan", switch_account=switch_account)
    try:
        profile_guard = browser_profile_lock(timeout_seconds=600) if platform == "meituan" else nullcontext()
        with profile_guard, sync_playwright() as playwright:
            context = playwright.chromium.launch_persistent_context(
                user_data_dir=str(profile_path(platform)),
                channel="msedge",
                headless=False,
                chromium_sandbox=True,
                no_viewport=True,
                locale="zh-CN",
                timezone_id="Asia/Shanghai",
                args=["--start-maximized"],
            )
            diagnostic.attach(context)
            if platform == "meituan":
                context.add_init_script("Object.defineProperty(Navigator.prototype, 'webdriver', {get: () => false});")
            required_cookies = (
                {"mebsid"}
                if platform == "meituan"
                else ({"usertoken", "usersign"} if platform == "ctrip" else set())
            )
            had_session = required_cookies.issubset(cookie_names(context))
            if platform == "xuanzhu":
                had_session = bool(cookie_header(context, info["url"]))
            if platform == "zhuzher":
                # 专用浏览器重开后可能仅剩部分 Cookie，避免与配置中的会话混用。
                context.clear_cookies()
                had_session = not switch_account and zhuzher_login.restore_session(
                    context, runner.load_settings().get("zhuzher") or {})
            elif switch_account:
                context.clear_cookies()
                had_session = False
            page = initial_login_page(context, platform)
            diagnostic.phase("opening_login", had_session=had_session)
            navigate(page, initial_login_url(platform, had_session))

            if platform == "meituan":
                diagnostic.phase("waiting_main")
                page = wait_for_auth(context, platform, {"mebsid"}, "请在Edge中完成美团登录")
                write_status(platform, "syncing", "美团主站已登录，正在同步EB会话")
                diagnostic.phase("opening_eb")
                navigate(page, info["eb_url"])
                page = wait_for_auth(context, platform, {"mebsid", "ebbsid"}, "请完成美团EB登录")
            else:
                page = wait_for_auth(
                    context,
                    platform,
                    required_cookies,
                    f"请在Edge中完成{info['label']}登录",
                )

            protected_url = info["eb_url"] if platform == "meituan" else info["url"]
            diagnostic.phase("validating")
            if platform != "zhuzher" and (platform != "meituan" or page.url != protected_url):
                navigate(page, protected_url)
            validate_protected_page(page, platform)
            if platform == "zhuzher" and not zhuzher_login.at_front_desk(page):
                raise RuntimeError("住哲云未进入房态首页，请确认门店和班次")
            diagnostic.phase("saving")
            identity = xuanzhu_login.hotel_identity(page) if platform == "xuanzhu" else None
            if platform == "zhuzher":
                cookie = cookie_header(context, info["url"])
                identity = zhuzher_login.hotel_identity(cookie)
                if zhuzher_login.open_reports(context):
                    identity["report_cookie"] = cookie_header(context, zhuzher_login.REPORT_URL)
                elif not had_session:
                    identity["report_cookie"] = ""
                count = save_cookies(platform, context, identity=identity, verified_cookie=cookie)
            else:
                count = save_cookies(platform, context, identity=identity) if identity else save_cookies(platform, context)
            diagnostic.finish("success")
            refresh_identity = identity is None and (switch_account or not had_session)
            write_status(
                platform,
                "success",
                f"{info['label']}已登录 · {identity['hotel_name']}" if identity else f"{info['label']}Cookie已自动保存",
                cookie_count=count,
                completed_at=now_text(),
            )
            show_success(context, platform, count)
            if platform == "meituan":
                def promotion_saved():
                    write_status(platform, "success", "美团推广后台 Cookie 已自动更新", completed_at=now_text())
                with watch_promotion_cookie(context, cookie_header, promotion_saved):
                    keep_open(context, platform)
            elif had_session and platform != "xuanzhu":
                keep_open(context, platform)
            else:
                time.sleep(3)
            try:
                context.close()
            except PlaywrightError:
                pass
        if refresh_identity:
            try:
                result = refresh_hotel_settings(platform)
            except Exception as exc:
                result = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
            if result.get("ok"):
                hotel_name = str(result.get("hotel_name") or "").strip()
                message = f"{info['label']}Cookie\u548c\u9152\u5e97\u53c2\u6570\u5df2\u66f4\u65b0"
                if hotel_name:
                    message += f"\uff1a{hotel_name}"
                write_status(platform, "success", message, completed_at=now_text(), pid=0)
            else:
                write_status(
                    platform,
                    "success",
                    f"{info['label']}Cookie\u5df2\u4fdd\u5b58\uff1b\u8b66\u544a\uff1a\u9152\u5e97\u53c2\u6570\u672a\u66f4\u65b0\uff1a{result.get('error')}",
                    completed_at=now_text(),
                    pid=0,
                )
        return 0
    except LoginCancelled as exc:
        diagnostic.finish("cancelled")
        write_status(platform, "cancelled", str(exc))
        return 1
    except Exception as exc:
        diagnostic.finish("failed")
        write_status(platform, "failed", f"{type(exc).__name__}: {exc}")
        return 2
    finally:
        diagnostic.finish("ended")
        stop_profile_edge_processes(platform)
        stop_path(platform).unlink(missing_ok=True)
        status = read_status(platform)
        if status.get("pid"):
            write_status(
                platform,
                str(status.get("status") or "cancelled"),
                str(status.get("message") or "登录助手已退出"),
                pid=0,
            )


def main() -> int:
    parser = argparse.ArgumentParser(description="OTA可见Edge登录助手")
    parser.add_argument("platform", choices=sorted(PLATFORMS))
    parser.add_argument("--switch-account", action="store_true")
    args = parser.parse_args()
    return run(args.platform, args.switch_account)


if __name__ == "__main__":
    raise SystemExit(main())
