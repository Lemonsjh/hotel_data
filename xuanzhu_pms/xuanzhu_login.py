"""选住单店后台登录与门店识别。"""

import re


LOGIN_URL = "https://admin.78plat.com/admin/do/login/"
HOME_URL = "https://admin.78plat.com/admin/do/dataAnalysis/index"


def hotel_identity(page):
    for text in page.locator("#navbar a.navbar-brand").all_inner_texts():
        identity = parse_hotel_brand(text)
        if identity:
            return identity
    raise RuntimeError("选住后台未返回登录门店名称和编号")


def parse_hotel_brand(text):
    match = re.fullmatch(r"\s*(\S[\s\S]*?)\s*\[(\d+)\]\s*", text)
    if match:
        hotel_name, hotel_code = match.groups()
        return {"hotel_name": hotel_name, "hotel_code": hotel_code}
    return None
