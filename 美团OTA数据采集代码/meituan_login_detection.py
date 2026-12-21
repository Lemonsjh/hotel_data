from urllib.parse import urljoin, urlsplit


def is_main_login_url(url: object) -> bool:
    if not isinstance(url, str):
        return False
    parsed = urlsplit(url)
    return parsed.hostname in {"me.meituan.com", "eb.meituan.com"} and parsed.path.rstrip("/") in {
        "/login", "/login/index.html",
    }


def check_main_login_url(url: object) -> None:
    if is_main_login_url(url):
        raise RuntimeError("OTA_AUTH_REQUIRED[meituan]: 美团已跳转至登录页")


def check_main_login_response(response, endpoint: str) -> None:
    check_main_login_url(getattr(response, "url", None))
    status_code = getattr(response, "status_code", None)
    if isinstance(status_code, int) and 300 <= status_code < 400:
        headers = getattr(response, "headers", None) or {}
        if location := headers.get("Location"):
            check_main_login_url(urljoin(endpoint, location))


def check_promotion_login(page) -> None:
    check_main_login_url(page.url)
    for frame in page.frames:
        url = urlsplit(frame.url)
        if url.hostname == "epassport.meituan.com" and url.path.split("/")[1:2] == ["oauth-login"]:
            raise RuntimeError("OTA_AUTH_REQUIRED[meituan_promotion]: 美团推广通需要重新登录")
