"""Turn natural-language edit requests into structured plan changes."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, fields, replace
from datetime import datetime
from http.client import HTTPException
from typing import Any
from urllib.request import Request as UrlRequest
from urllib.request import urlopen

from .config import DeepSeekConfig
from .models import TravelMode
from .planning import PlanOptions
from .service import ComparisonRequest

_SYSTEM_PROMPT = """你是「会合点」双人见面规划助手的意图解析器。
根据当前规划条件和用户指令，只输出一个 JSON 对象。

可修改字段（只输出用户明确要求修改的字段）：
- mode_a: A 的交通方式，"transit"（地铁公交）或 "driving"（驾车）
- mode_b: B 的交通方式，取值同上
- dining: 餐饮偏好关键词，例如 "火锅"
- activity: 饭后活动关键词，例如 "桌游"、"室内"
- budget_yuan: 每人餐饮与活动预算，数字
- max_one_way_minutes: 双方各自的单程时间上限，整数分钟
- meet_time: 见面时间，格式 "YYYY-MM-DD HH:MM"
- preferred: 自选会合地点
- fixed: true 表示把 preferred 设为固定会合点
- clarification: 信息不足时向用户提出的问题

规则：
1. 不要修改用户没有提到的字段。
2. 不要编造地点、日期或预算。
3. 无法确定用户意图时，只返回 clarification。
4. 只输出 JSON，不要 Markdown 代码块。"""

_MODE_ALIASES: dict[str, TravelMode] = {
    "地铁": "transit",
    "公交": "transit",
    "公共交通": "transit",
    "公交车": "transit",
    "开车": "driving",
    "驾车": "driving",
    "自驾": "driving",
    "打车": "taxi",
    "步行": "walking",
    "走路": "walking",
    "骑行": "bicycling",
    "骑车": "bicycling",
    "单车": "bicycling",
}
_MODE_MENTION = re.compile(r"([AaBb])([^AaBb，,。；;！!？?\n]{0,20})")
_BUDGET_PATTERN = re.compile(r"(?:预算|人均|每人)[^\d]{0,10}(\d+(?:\.\d+)?)")
_LIMIT_PATTERN = re.compile(r"(?:单程|上限|路程|通勤)[^\d]{0,10}(\d+)\s*(?:分钟|分)")
_TIME_PATTERN = re.compile(r"(\d{4})-(\d{1,2})-(\d{1,2})[ T](\d{1,2}):(\d{2})")
_DINING_WORDS = (
    "日本料理",
    "火锅",
    "日料",
    "中餐",
    "西餐",
    "烤肉",
    "烧烤",
    "川菜",
    "粤菜",
    "素食",
    "海鲜",
    "面馆",
    "面条",
    "咖啡",
    "甜品",
    "小吃",
)
_ACTIVITY_WORDS = (
    "剧本杀",
    "桌游",
    "密室",
    "KTV",
    "电影",
    "展览",
    "博物馆",
    "公园",
    "桌球",
    "保龄球",
    "游戏厅",
    "演唱会",
    "逛街",
    "购物",
    "室内",
    "户外",
)
_NEGATIONS = ("不吃", "不要", "不想", "别", "取消")


@dataclass(frozen=True)
class EditIntent:
    mode_a: TravelMode | None = None
    mode_b: TravelMode | None = None
    dining: str | None = None
    activity: str | None = None
    budget_yuan: float | None = None
    max_one_way_minutes: int | None = None
    meet_time: datetime | None = None
    preferred: str | None = None
    fixed: bool | None = None
    candidates: tuple[str, ...] | None = None
    clarification: str | None = None
    source: str = "rules"

    def changes(self) -> dict[str, Any]:
        return {
            item.name: getattr(self, item.name)
            for item in fields(self)
            if item.name not in {"clarification", "source"}
            and getattr(self, item.name) is not None
        }


def parse_edit(
    instruction: str,
    request: ComparisonRequest,
    options: PlanOptions,
    deepseek: DeepSeekConfig | None = None,
    *,
    timeout: float = 20.0,
) -> EditIntent:
    """Parse an instruction with DeepSeek when available, then fall back to rules."""
    instruction = (instruction or "").strip()
    if not instruction:
        return EditIntent(clarification="请输入想修改的条件。", source="rules")

    if deepseek is not None:
        intent = _deepseek_edit(instruction, request, options, deepseek, timeout)
        if intent is not None:
            return intent
    return _rule_edit(instruction)


def intent_from_mapping(changes: dict[str, Any]) -> EditIntent:
    """Validate structured edits sent by the web client."""
    if not isinstance(changes, dict):
        raise ValueError("结构化修改应为对象。")
    allowed = {
        item.name
        for item in fields(EditIntent)
        if item.name not in {"clarification", "source"}
    }
    unknown = sorted(set(changes) - allowed)
    if unknown:
        raise ValueError(f"不支持修改这些字段：{', '.join(unknown)}。")
    return _intent_from_dict(changes, source="structured", default_clarification=False)


def apply_intent(
    request: ComparisonRequest,
    options: PlanOptions,
    intent: EditIntent,
) -> tuple[ComparisonRequest, PlanOptions, dict[str, Any]]:
    """Apply non-null intent fields and return the updated conditions and changes."""
    new_request = request
    new_options = options
    changes: dict[str, Any] = {}

    if intent.mode_a is not None and intent.mode_a != request.mode_a:
        new_request = replace(new_request, mode_a=intent.mode_a)
        changes["mode_a"] = intent.mode_a
    if intent.mode_b is not None and intent.mode_b != request.mode_b:
        new_request = replace(new_request, mode_b=intent.mode_b)
        changes["mode_b"] = intent.mode_b

    if intent.dining is not None and intent.dining != options.dining:
        new_options = replace(new_options, dining=intent.dining)
        changes["dining"] = intent.dining
    if intent.activity is not None and intent.activity != options.activity:
        new_options = replace(new_options, activity=intent.activity)
        changes["activity"] = intent.activity

    if intent.budget_yuan is not None:
        if intent.budget_yuan < 0:
            raise ValueError("每人预算必须大于或等于零。")
        if intent.budget_yuan != options.budget_yuan:
            new_options = replace(new_options, budget_yuan=intent.budget_yuan)
            changes["budget_yuan"] = intent.budget_yuan

    if intent.max_one_way_minutes is not None:
        if intent.max_one_way_minutes < 0:
            raise ValueError("单程时间上限必须大于或等于零。")
        seconds = int(intent.max_one_way_minutes * 60)
        if seconds != request.max_one_way_seconds:
            new_request = replace(new_request, max_one_way_seconds=seconds)
            changes["max_one_way_minutes"] = intent.max_one_way_minutes

    if intent.meet_time is not None and intent.meet_time != options.meet_time:
        new_options = replace(new_options, meet_time=intent.meet_time)
        changes["meet_time"] = intent.meet_time.strftime("%Y-%m-%d %H:%M")

    if intent.preferred is not None:
        preferred = intent.preferred.strip()
        if not preferred:
            raise ValueError("自选地点不能为空。")
        if preferred != request.preferred:
            new_request = replace(new_request, preferred=preferred)
            changes["preferred"] = preferred

    if intent.candidates is not None:
        candidates = tuple(item.strip() for item in intent.candidates if item.strip())
        if candidates != request.candidates:
            new_request = replace(new_request, candidates=candidates)
            changes["candidates"] = list(candidates)

    if intent.fixed is not None and intent.fixed != options.fixed:
        new_options = replace(new_options, fixed=intent.fixed)
        changes["fixed"] = intent.fixed

    if new_options.fixed:
        if not new_request.preferred:
            raise ValueError("固定会合点需要提供一个自选地点。")
        if new_request.candidates:
            new_request = replace(new_request, candidates=())
            changes["candidates"] = []

    return new_request, new_options, changes


def _deepseek_edit(
    instruction: str,
    request: ComparisonRequest,
    options: PlanOptions,
    config: DeepSeekConfig,
    timeout: float,
) -> EditIntent | None:
    payload = {
        "model": config.model,
        "messages": [
            {"role": "system", "content": _SYSTEM_PROMPT},
            {
                "role": "user",
                "content": json.dumps(
                    {
                        "当前条件": _conditions(request, options),
                        "用户指令": instruction,
                    },
                    ensure_ascii=False,
                ),
            },
        ],
        "temperature": 0,
        "response_format": {"type": "json_object"},
        "stream": False,
    }
    url_request = UrlRequest(
        f"{config.base_url}/chat/completions",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {config.api_key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urlopen(url_request, timeout=max(1.0, timeout)) as response:
            data = json.load(response)
        content = data["choices"][0]["message"]["content"]
        if not isinstance(content, str):
            return None
        parsed = _load_json_object(content)
        return _intent_from_dict(
            parsed, source="deepseek", default_clarification=True
        )
    except (OSError, HTTPException, ValueError, KeyError, TypeError, IndexError):
        return None


def _conditions(request: ComparisonRequest, options: PlanOptions) -> dict[str, Any]:
    return {
        "city": request.city,
        "origin_a": request.origin_a,
        "origin_b": request.origin_b,
        "mode_a": request.mode_a,
        "mode_b": request.mode_b,
        "candidates": list(request.candidates),
        "preferred": request.preferred,
        "max_one_way_minutes": (
            None
            if request.max_one_way_seconds is None
            else request.max_one_way_seconds // 60
        ),
        "meet_time": options.meet_time.strftime("%Y-%m-%d %H:%M"),
        "budget_yuan": options.budget_yuan,
        "dining": options.dining,
        "activity": options.activity,
        "fixed": options.fixed,
    }


def _load_json_object(content: str) -> dict[str, Any]:
    text = content.strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].strip().startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError("模型返回的不是 JSON 对象。")
    return data


def _intent_from_dict(
    data: dict[str, Any],
    *,
    source: str,
    default_clarification: bool,
) -> EditIntent:
    intent = EditIntent(
        mode_a=_mode(data.get("mode_a")),
        mode_b=_mode(data.get("mode_b")),
        dining=_text(data.get("dining")),
        activity=_text(data.get("activity")),
        budget_yuan=_number(data.get("budget_yuan")),
        max_one_way_minutes=_integer(data.get("max_one_way_minutes")),
        meet_time=_datetime(data.get("meet_time")),
        preferred=_text(data.get("preferred")),
        fixed=data.get("fixed") if isinstance(data.get("fixed"), bool) else None,
        candidates=_candidates(data.get("candidates")),
        clarification=_text(data.get("clarification")),
        source=source,
    )
    if default_clarification and not intent.changes() and not intent.clarification:
        return replace(
            intent,
            clarification="没有识别到需要修改的条件，请换一种说法。",
        )
    return intent


def _rule_edit(instruction: str) -> EditIntent:
    text = instruction.strip()
    mode_a: TravelMode | None = None
    mode_b: TravelMode | None = None
    for match in _MODE_MENTION.finditer(text):
        clause = match.group(2)
        found = [
            (clause.find(word), mode)
            for word, mode in _MODE_ALIASES.items()
            if word in clause
        ]
        if not found:
            continue
        mode = min(found)[1]
        if match.group(1).upper() == "A":
            mode_a = mode
        else:
            mode_b = mode

    budget_match = _BUDGET_PATTERN.search(text)
    budget = float(budget_match.group(1)) if budget_match else None

    limit_match = _LIMIT_PATTERN.search(text)
    limit = int(limit_match.group(1)) if limit_match else None

    time_match = _TIME_PATTERN.search(text)
    meet_time = None
    if time_match:
        try:
            values = [int(value) for value in time_match.groups()]
            meet_time = datetime(values[0], values[1], values[2], values[3], values[4])
        except ValueError:
            meet_time = None

    dining = _find_word(text, _DINING_WORDS)
    activity = _find_word(text, _ACTIVITY_WORDS)

    intent = EditIntent(
        mode_a=mode_a,
        mode_b=mode_b,
        dining=dining,
        activity=activity,
        budget_yuan=budget,
        max_one_way_minutes=limit,
        meet_time=meet_time,
        source="rules",
    )
    if not intent.changes():
        return replace(
            intent,
            clarification=(
                "没有识别到需要修改的条件，可以说「B 改坐地铁」、"
                "「预算改成 200 元」或「吃完想玩桌游」。"
            ),
        )
    return intent


def _find_word(text: str, words: tuple[str, ...]) -> str | None:
    lowered = text.lower()
    for word in words:
        start = 0
        while (index := lowered.find(word.lower(), start)) >= 0:
            before = text[max(0, index - 4):index]
            if not any(negation in before for negation in _NEGATIONS):
                return word
            start = index + len(word)
    return None


def _mode(value: Any) -> TravelMode | None:
    if not isinstance(value, str):
        return None
    normalized = value.strip().lower()
    if normalized == "transit":
        return "transit"
    if normalized == "driving":
        return "driving"
    if normalized == "taxi":
        return "taxi"
    if normalized == "walking":
        return "walking"
    if normalized == "bicycling":
        return "bicycling"
    return _MODE_ALIASES.get(value.strip())


def _text(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value or None


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        number = float(value)
    except ValueError:
        return None
    return number if number >= 0 else None


def _integer(value: Any) -> int | None:
    number = _number(value)
    if number is None or not float(number).is_integer():
        return None
    return int(number)


def _datetime(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value
    if not isinstance(value, str):
        return None
    text = value.strip()
    for pattern in ("%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(text, pattern)
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def _candidates(value: Any) -> tuple[str, ...] | None:
    if not isinstance(value, list):
        return None
    return tuple(str(item).strip() for item in value if str(item).strip())
