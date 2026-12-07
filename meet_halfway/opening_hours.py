"""Read the opening-hours text returned by AMap for a given weekday."""

import re
from datetime import datetime
from typing import Literal

_DAY_NAMES = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6}
_TIME_RANGE = re.compile(r"(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})")
_DAY_RANGE = re.compile(
    r"(?:周|星期)\s*([一二三四五六日天])\s*(?:至|到|-)\s*(?:周|星期)\s*([一二三四五六日天])"
)
_DAY_TOKEN = re.compile(r"(?:周|星期)?\s*([一二三四五六日天])")

OpenStatus = Literal["open", "closed", "unknown"]


def parse_opening_hours(text: str | None, weekday: int) -> list[tuple[int, int]] | None:
    """Return open minute intervals for a weekday, or None when the text is unreadable.

    ``weekday`` uses 0 for Monday. An interval end can exceed 1440 when the
    venue closes after midnight. An empty list means the venue is known to be
    closed that day.
    """
    if not text or not text.strip():
        return None
    if not 0 <= weekday <= 6:
        raise ValueError("weekday 应在 0 到 6 之间。")

    intervals: list[tuple[int, int]] = []
    for raw_segment in _normalize(text).split(";"):
        segment = raw_segment.strip()
        if not segment:
            continue
        for prefix in ("营业时间", "开放时间", "营业时段"):
            if segment.startswith(prefix):
                segment = segment[len(prefix):]
        segment = segment.lstrip(": ").strip()
        if not segment:
            return None
        if any(word in segment for word in ("休息", "闭馆", "暂停营业", "节假日")):
            return None
        match = _TIME_RANGE.search(segment)
        if match is None:
            if "24小时" in segment or "全天" in segment:
                day_text = (
                    segment.replace("24小时营业", "")
                    .replace("全天营业", "")
                    .replace("24小时", "")
                    .replace("全天", "")
                )
                days = _weekdays(day_text)
                if days is None:
                    return None
                if weekday in days:
                    intervals.append((0, 1440))
                continue
            return None

        day_text = segment[: match.start()]
        days = _weekdays(day_text)
        if days is None:
            return None
        if weekday not in days:
            continue

        for time_match in _TIME_RANGE.finditer(segment):
            parsed = _interval(time_match)
            if parsed is None:
                return None
            intervals.append(parsed)

    intervals.sort()
    return intervals


def opening_status(text: str | None, start: datetime, end: datetime) -> OpenStatus:
    """Tell whether the interval is covered, outside, or cannot be checked."""
    intervals = parse_opening_hours(text, start.weekday())
    if intervals is None:
        return "unknown"

    start_minutes = start.hour * 60 + start.minute
    duration = (end - start).total_seconds() / 60
    end_minutes = start_minutes + round(duration)
    for opens, closes in intervals:
        if opens <= start_minutes and end_minutes <= closes:
            return "open"
    return "closed"


def _normalize(text: str) -> str:
    for source, target in (
        ("：", ":"),
        ("～", "-"),
        ("~", "-"),
        ("—", "-"),
        ("–", "-"),
        ("－", "-"),
        ("，", ","),
        ("、", ","),
        ("；", ";"),
        ("\n", ";"),
    ):
        text = text.replace(source, target)
    return text


def _weekdays(day_text: str) -> set[int] | None:
    if not day_text.strip():
        return set(range(7))
    if "节假日" in day_text:
        return None
    if "每天" in day_text or "每日" in day_text:
        return set(range(7))
    if "工作日" in day_text:
        return set(range(5))
    if "周末" in day_text:
        return {5, 6}

    days: set[int] = set()
    matched = False
    for piece in day_text.split(","):
        piece = piece.strip()
        if not piece:
            continue
        day_range = _DAY_RANGE.search(piece)
        if day_range is not None:
            first, last = _DAY_NAMES[day_range.group(1)], _DAY_NAMES[day_range.group(2)]
            if first <= last:
                days.update(range(first, last + 1))
            else:
                days.update(range(first, 7))
                days.update(range(last + 1))
            matched = True
            piece = piece[day_range.end():]
        tokens = _DAY_TOKEN.findall(piece)
        if tokens:
            days.update(_DAY_NAMES[token] for token in tokens)
            matched = True
        elif not matched and day_range is None:
            return None

    return days if matched else None


def _interval(match: re.Match[str]) -> tuple[int, int] | None:
    hour_a, minute_a, hour_b, minute_b = (int(value) for value in match.groups())
    if not (0 <= hour_a <= 23 and 0 <= minute_a <= 59):
        return None
    if not (0 <= hour_b <= 24 and 0 <= minute_b <= 59):
        return None
    if hour_b == 24 and minute_b != 0:
        return None

    start = hour_a * 60 + minute_a
    end = hour_b * 60 + minute_b
    if end <= start:
        end += 1440
    return start, end
