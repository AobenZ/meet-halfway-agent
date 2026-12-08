"""Heuristics for whether a venue is likely open to the general public."""

import re
from typing import Literal

Accessibility = Literal["public", "restricted", "unknown"]

_PUBLIC_MARKERS = ("对外开放", "对外", "公众", "游客", "访客", "市民")
_INSTITUTION = (
    r"(大学|学院|学校|中学|小学|幼儿园|校区|校园|医院|卫生院|政府|机关|党校|"
    r"法院|检察院|公安局|派出所|部队|军区|警备|监狱|看守所|营区)"
)
_VENUE = r"(食堂|饭堂|餐厅|咖啡厅|小卖部|超市|便利店)"
_STAFF = r"(学生|教职工|教工|员工|职工|内部|单位|公司|集团|工厂)"
_RESTRICTED_PATTERNS = (
    re.compile(_INSTITUTION + r"(?!路|街|道|巷|号|站|地铁|城).{0,12}" + _VENUE),
    re.compile(_VENUE + r".{0,12}" + _INSTITUTION),
    re.compile(_STAFF + r".{0,8}" + _VENUE),
    re.compile(_INSTITUTION + r".{0,10}(校区|校园|校内|院区)"),
    re.compile(r"(校内|校园内|校区内|医院内|大院内|营区内|厂区内|单位内)"),
)


def classify_accessibility(name: str, address: str = "") -> Accessibility:
    """Classify a venue as public, restricted, or unknown from its map text."""
    text = f"{name} {address}".strip()
    if not text:
        return "unknown"
    if any(marker in text for marker in _PUBLIC_MARKERS):
        return "public"
    if any(pattern.search(text) for pattern in _RESTRICTED_PATTERNS):
        return "restricted"
    return "unknown"
