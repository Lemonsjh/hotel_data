"""美团推广通与携程金字塔账户余额的最新快照。"""
import os
import re
from datetime import datetime
from decimal import Decimal, InvalidOperation

import requests

from ota_mysql_writer import sync_table

TABLE = 'ota_promotion_balance'
HEADERS = ['hotel_id', 'platform_scope', 'promotion_type', 'promotion_type_name',
           'total_balance', 'account_balance', 'coupon_balance', 'currency', 'snapshot_time']
URLS = {
    'meituan': 'https://ebmidas.dianping.com/shopdiy/common/ajax/queryFinanceInfo',
    'ctrip': 'https://ebooking.ctrip.com/toolcenter/api/specialAccount/fetchSpecialAccount?hostType=HE',
}


def amount(value, *, required=False):
    if value is None or value == '':
        if required:
            raise RuntimeError('余额接口缺少账户余额')
        return None
    try:
        text = str(value).strip()
        if re.fullmatch(r'[+-]?\d{1,3}(?:,\d{3})+(?:\.\d+)?', text):
            text = text.replace(',', '')
        result = Decimal(text)
        if not result.is_finite():
            raise ValueError
        return result
    except (InvalidOperation, ValueError):
        raise RuntimeError('余额接口返回了无效金额') from None


def build_row(platform, payload, hotel_id, captured_at):
    if not hotel_id:
        raise RuntimeError('请先配置内部酒店 ID')
    if not isinstance(payload, dict):
        raise RuntimeError('余额接口响应无效')
    if platform == 'meituan':
        data = payload.get('msg')
        if payload.get('code') != 200 or not isinstance(data, dict):
            raise RuntimeError('美团推广通余额接口未成功，请检查推广后台登录状态')
        return [hotel_id, platform, 'promotion_tong', '推广通', amount(data.get('balance'), required=True),
                None, None, 'CNY', captured_at]
    if platform == 'ctrip':
        data = payload.get('data')
        if payload.get('code') != 0 or not isinstance(data, dict) or data.get('specialAccountType') != 'Pyramid':
            raise RuntimeError('携程金字塔余额接口未成功，请检查登录状态')
        return [hotel_id, platform, 'pyramid', '金字塔', amount(data.get('totalBalance'), required=True),
                amount(data.get('accountBalance')), amount(data.get('couponBalance')),
                data.get('currency') or 'CNY', captured_at]
    raise ValueError('不支持的平台')


def fetch_balance(platform):
    if platform != 'ctrip':
        raise ValueError('美团余额请通过浏览器采集入口执行')
    cookie = os.environ.get('CTRIP_COOKIE', '').strip()
    if not cookie:
        raise RuntimeError('请先配置平台登录 Cookie')
    headers = {'Cookie': cookie, 'User-Agent': 'Mozilla/5.0', 'Accept': 'application/json, text/plain, */*',
               'Referer': 'https://ebooking.ctrip.com/toolcenter/cpc/pyramid'}
    try:
        response = requests.post(URLS[platform], headers=headers, timeout=30, allow_redirects=False,
                                 data={'accountType': 'Hotel', 'specialAccountType': 'Pyramid'})
        from urllib.parse import urljoin, urlsplit
        target = response.url
        if 300 <= response.status_code < 400 and response.headers.get('Location'):
            target = urljoin(URLS[platform], response.headers['Location'])
        parsed = urlsplit(target)
        if parsed.hostname == 'ebooking.ctrip.com' and parsed.path.rstrip('/') in {'/login', '/login/index', '/login/index.html'}:
            raise RuntimeError('OTA_AUTH_REQUIRED[ctrip]: Ctrip login session redirected to the login page')
        response.raise_for_status()
        return response.json()
    except (requests.RequestException, ValueError):
        raise RuntimeError(f'{platform} 推广余额接口请求失败或登录已失效') from None


def main(platform, fetcher=None):
    payload = fetcher() if fetcher else fetch_balance(platform)
    row = build_row(platform, payload, os.environ.get('HOTEL_ID', '').strip(), datetime.now())
    sync_table(TABLE, HEADERS, [row])
    print(f'{platform} promotion balance snapshot saved')
    return 0
