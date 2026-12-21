"""去呼呼 PMS 的账号密码登录（纯标准库 RSA PKCS#1 v1.5 加密）。"""
from __future__ import annotations

import base64
import os
import re
from datetime import datetime
from typing import Any
from urllib.parse import quote

import requests


LOGIN_BASE_URL = "https://i.quhuhu.com"
PMS_BASE_URL = "https://jd.quhuhu.com"
LOGIN_PAGE_URL = f"{LOGIN_BASE_URL}/action/loginIndex?bizType=pms"
LOGIN_API_URL = f"{LOGIN_BASE_URL}/action/login/userLogin"
ROOM_STATUS_URL = f"{PMS_BASE_URL}/roomStatus/forwardRoomStatus.htm"

# 去呼呼官网登录页前端 JSEncrypt 使用的 1024-bit RSA SPKI 公钥
PUBLIC_KEY_B64 = (
    "MIGfMA0GCSqGSIb3DQEBAQUAA4GNADCBiQKBgQCKEBsJF18YT27seEr3NyXcv2pe"
    "uwZ4VrthPa1oJyXHHgtwAU7sf/C9ChE/G0nfviT5EQgOXRCxBySB9jRBanYGWQS2"
    "udmfkTvUZFcB9xmU9/KhR7WZ8kySrn+ObvjyEEYeYUoeQ1811eD8XaSh1Wq/Sh5N"
    "mxWC6yeknDZ+VVF97wIDAQAB"
)


def _read_der_tlv(data: bytes, offset: int) -> tuple[int, bytes, int]:
    if offset >= len(data):
        raise ValueError("DER 数据意外结束")
    tag = data[offset]
    offset += 1
    first = data[offset]
    offset += 1
    if first & 0x80:
        num_bytes = first & 0x7F
        length = int.from_bytes(data[offset : offset + num_bytes], "big")
        offset += num_bytes
    else:
        length = first
    value = data[offset : offset + length]
    return tag, value, offset + length


def parse_spki_rsa_public_key(key_b64: str = PUBLIC_KEY_B64) -> tuple[int, int]:
    """从 Base64 编码的 X.509 SubjectPublicKeyInfo 解析 RSA (n, e)。"""
    raw = base64.b64decode(key_b64)
    tag, spki_body, _ = _read_der_tlv(raw, 0)
    if tag != 0x30:
        raise ValueError("无效的 SPKI 公钥结构")
    _, _, pos = _read_der_tlv(spki_body, 0)  # AlgorithmIdentifier
    bs_tag, bit_string, _ = _read_der_tlv(spki_body, pos)
    if bs_tag != 0x03 or not bit_string or bit_string[0] != 0x00:
        raise ValueError("无效的 RSA BIT STRING")
    key_tag, key_body, _ = _read_der_tlv(bit_string[1:], 0)
    if key_tag != 0x30:
        raise ValueError("无效的 RSAPublicKey 结构")
    n_tag, n_bytes, pos2 = _read_der_tlv(key_body, 0)
    e_tag, e_bytes, _ = _read_der_tlv(key_body, pos2)
    if n_tag != 0x02 or e_tag != 0x02:
        raise ValueError("无效的 RSA 整数参数")
    return int.from_bytes(n_bytes, "big"), int.from_bytes(e_bytes, "big")


def rsa_encrypt_pkcs1_v15(plaintext: str, key_b64: str = PUBLIC_KEY_B64) -> str:
    """与前端 JSEncrypt.encrypt 一致的 RSAES-PKCS1-v1_5 加密，返回 Base64。"""
    n, e = parse_spki_rsa_public_key(key_b64)
    k = (n.bit_length() + 7) // 8
    msg = plaintext.encode("utf-8")
    if len(msg) > k - 11:
        raise ValueError("去呼呼登录凭据超长，无法完成 RSA 加密")
    pad_len = k - len(msg) - 3
    padding = bytearray()
    while len(padding) < pad_len:
        padding.extend(b for b in os.urandom(pad_len - len(padding) + 8) if b != 0)
    em = b"\x00\x02" + bytes(padding[:pad_len]) + b"\x00" + msg
    ciphertext = pow(int.from_bytes(em, "big"), e, n).to_bytes(k, "big")
    return base64.b64encode(ciphertext).decode("ascii")


def _encode_cookie_value(value: Any) -> str:
    """与前端 js-cookie 一致地对非 ASCII Cookie 值进行 URL 编码，避免 HTTP 头 latin-1 报错。"""
    return quote(str(value), safe="#$&+:<>=/?@[]^`{|}")


def _extract_hotel_name(html: str) -> str:
    """尝试从去呼呼房态页 HTML 中提取当前门店名称（未命中时返回空串）。"""
    for pattern in (
        r'"hotelName"\s*:\s*"([^"\\]{1,100})"',
        r"'hotelName'\s*:\s*'([^'\\]{1,100})'",
        r'"innName"\s*:\s*"([^"\\]{1,100})"',
        r"hotelName\s*[:=]\s*['\"]([^'\"\\]{1,100})['\"]",
    ):
        match = re.search(pattern, html)
        if match and match.group(1).strip():
            return match.group(1).strip()
    return ""


def _extract_hotel_no(html: str) -> str:
    """尝试从去呼呼房态页 HTML 中提取当前门店编号 hotelNo（未命中时返回空串）。"""
    match = re.search(r"hotelNo\s*[:=]\s*['\"]([A-Za-z0-9_-]{4,64})['\"]", html)
    return match.group(1).strip() if match else ""


def authenticate(
    session: requests.Session,
    username: str,
    password: str,
    *,
    now: datetime | None = None,
) -> dict[str, str]:
    """按去呼呼官网账号密码登录协议提交认证，返回识别到的酒店信息。"""
    account = username.strip()
    if not account or not password:
        raise ValueError("请填写去呼呼的账号和密码。")

    # 1. 先访问一次登录页以建立初始会话 Cookie
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36 Edg/126.0.0.0"
        ),
        "Accept": "application/json, text/plain, */*",
    }
    try:
        session.get(LOGIN_PAGE_URL, headers={"User-Agent": headers["User-Agent"]}, timeout=20)
    except requests.RequestException:
        raise ValueError("无法连接去呼呼 PMS 登录页，请检查网络后重试。") from None

    # 2. 按前端 dateUtil.format(new Date, "yyyyMMddhhmmss")（24 小时制）拼接并 RSA 加密
    stamp = (now or datetime.now()).strftime("%Y%m%d%H%M%S")
    form = {
        "username": rsa_encrypt_pkcs1_v15(f"{stamp}{account}"),
        "password": rsa_encrypt_pkcs1_v15(f"{stamp}{password}"),
        "rememberMe": "true",
        "bizType": "pms",
        "agreed": "true",
    }
    try:
        response = session.post(
            LOGIN_API_URL,
            data=form,
            headers={
                **headers,
                "Origin": LOGIN_BASE_URL,
                "Referer": LOGIN_PAGE_URL,
                "X-Requested-With": "XMLHttpRequest",
            },
            timeout=20,
            allow_redirects=False,
        )
    except requests.RequestException:
        raise ValueError("无法连接去呼呼 PMS，请检查网络后重试。") from None

    if response.status_code != 200:
        raise ValueError(f"去呼呼登录接口返回 HTTP {response.status_code}。")
    try:
        result: Any = response.json()
    except ValueError:
        raise ValueError("去呼呼登录接口未返回有效的登录结果。") from None
    if not isinstance(result, dict):
        raise ValueError("去呼呼登录接口未返回有效的登录结果。")

    code = str(result.get("code") or "").strip()
    if code == "1503":
        raise ValueError("去呼呼触发了图形验证码校验，请先在浏览器中登录一次或稍后再试。")
    if code == "1501":
        raise ValueError("去呼呼未接受登录，请核对账号和密码。")
    if code == "1502":
        raise ValueError("去呼呼提示验证码校验未通过，请稍后重试。")
    if code not in {"0000", "0"}:
        message = str(result.get("msg") or "").strip()
        detail = f"（{message}）" if message else f"（code={code or 'unknown'}）"
        raise ValueError(f"去呼呼未接受登录{detail}。")

    # 3. 同步前端写入 .quhuhu.com 域的会话标记 Cookie（与 js-cookie 一致做百分号编码）
    data = result.get("data") if isinstance(result.get("data"), dict) else {}
    for key in ("userId", "username", "expire"):
        val = data.get(key)
        if val is not None and str(val) != "":
            session.cookies.set(key, _encode_cookie_value(val), domain=".quhuhu.com", path="/")

    # 4. 访问房态页校验会话可进入 PMS 业务域，并尝试识别酒店名称与门店编号
    hotel_name = ""
    hotel_no = ""
    try:
        pms_resp = session.get(
            ROOM_STATUS_URL,
            headers={"User-Agent": headers["User-Agent"], "Referer": LOGIN_BASE_URL + "/"},
            timeout=20,
            allow_redirects=True,
        )
        if pms_resp.status_code == 200 and "loginIndex" not in pms_resp.url:
            hotel_name = _extract_hotel_name(pms_resp.text)
            hotel_no = _extract_hotel_no(pms_resp.text)
        elif "loginIndex" in pms_resp.url:
            raise ValueError("去呼呼账号已认证，但未能进入酒店房态页，请确认该账号已开通去呼呼酒店版权限。")
    except requests.RequestException:
        pass

    info = {"hotel_name": hotel_name}
    if hotel_no:
        info["hotel_no"] = hotel_no
    return info
