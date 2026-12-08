"""Turn natural-language edit requests into structured plan changes."""

from __future__ import annotations

import json
import re
import time
from dataclasses import asdict, dataclass, fields, replace
from datetime import datetime
from http.client import HTTPException
from typing import Any
from urllib.error import HTTPError
from urllib.request import Request as UrlRequest
from urllib.request import urlopen

from .config import DeepSeekConfig
from .models import TravelMode
from .planning import PlanOptions
from .service import ComparisonRequest

_SYSTEM_PROMPT = """你是「会合点」双人见面规划助手的意图解析器。
根据当前条件、当前方案、最近对话和用户指令，只输出一个 JSON 对象。

可修改字段（只输出用户明确要求修改的字段）：
- mode_a: A 的交通方式，取值 "transit"（公交地铁）、"driving"（驾车）、"taxi"（打车）、"walking"（步行）、"bicycling"（骑行）
- mode_b: B 的交通方式，取值同上
- dining: 餐饮偏好关键词，例如 "火锅"、"日料"
- activity: 饭后活动关键词，例如 "桌游"、"室内"
- budget_yuan: 每人餐饮与活动预算，数字
- max_one_way_minutes: 双方各自的单程时间上限，整数分钟
- meet_time: 见面时间，格式 "YYYY-MM-DD HH:MM"
- preferred: 自选会合地点
- fixed: true 表示把 preferred 设为固定会合点
- candidates: 候选会合点数组，字符串
- answer: 字符串。用户询问当前方案、推荐理由或比较结果时，用当前方案数据回答；不要修改条件
- clarification: 字符串。信息不足或需要用户确认时提问

规则：
1. 不要修改用户没有提到的字段。
2. 不要编造地点、日期、预算或评分。
3. 相对日期以「当前时间」为准，例如「本周六」「明天」。
4. 用户提到「第一家」「第二家」「那一家」时，按「当前方案」数组顺序理解。
5. 无法确定用户意图时，返回 clarification；能根据当前方案回答时，返回 answer。
6. 餐饮、饮品偏好使用 dining；活动、游玩使用 activity。喝咖啡、吃甜品属于 dining。
7. 用户表达否定或排除（不吃、不要、不想）时，不要生成「非火锅」「不吃火锅」这类值；没有明确正向替代时可以用 clarification 追问。如果同一句里还有其他可执行的修改，不要丢弃它们。
8. 与见面规划无关、闲聊或没有明确修改意图时，只返回 clarification；answer 只用于陈述性回答，不要在 answer 中反问。
9. 只输出 JSON，不要 Markdown 代码块。

示例：
- 用户：B 改坐地铁 → {"mode_b":"transit"}
- 用户：预算改成 200，吃完想玩桌游 → {"budget_yuan":200,"activity":"桌游"}
- 用户：想喝咖啡 → {"dining":"咖啡"}
- 用户：不想吃火锅 → {"clarification":"想换成什么餐饮偏好？"}
- 用户：不吃火锅，想玩桌游 → {"activity":"桌游","clarification":"餐饮想换成什么？"}
- 用户：今天天气不错 → {"clarification":"想调整哪项见面条件？"}
- 用户：第一家为什么比第二家贵？ → {"answer":"根据当前方案，第一家的餐厅人均 ..."}
- 用户：随便 → {"clarification":"想调整交通方式、预算，还是餐饮偏好？"}"""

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
class PlanSummary:
    plan_id: str
    area: str
    restaurant: str | None
    activity: str | None
    status: str
    route_a_seconds: int | None
    route_b_seconds: int | None
    longest_seconds: int | None
    difference_seconds: int | None
    total_cost_yuan: float | None
    pending: tuple[str, ...] = ()
    issues: tuple[str, ...] = ()


@dataclass(frozen=True)
class ConversationTurn:
    instruction: str
    changes: dict[str, Any]
    clarification: str | None = None
    answer: str | None = None
    source: str = "rules"


@dataclass(frozen=True)
class AgentContext:
    plans: tuple[PlanSummary, ...] = ()
    selected_plan_id: str | None = None
    recent_turns: tuple[ConversationTurn, ...] = ()
    pending_clarification: str | None = None
    current_time: datetime | None = None


_META_FIELDS = {
    "clarification",
    "answer",
    "source",
    "model",
    "latency_ms",
    "attempts",
    "fallback_reason",
    "prompt_tokens",
    "completion_tokens",
}
_CHANGE_FIELDS = {
    "mode_a",
    "mode_b",
    "dining",
    "activity",
    "budget_yuan",
    "max_one_way_minutes",
    "meet_time",
    "preferred",
    "fixed",
    "candidates",
}
_OUTPUT_FIELDS = _CHANGE_FIELDS | {"clarification", "answer"}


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
    answer: str | None = None
    source: str = "rules"
    model: str | None = None
    latency_ms: float | None = None
    attempts: int = 1
    fallback_reason: str | None = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None

    def changes(self) -> dict[str, Any]:
        return {
            item.name: getattr(self, item.name)
            for item in fields(self)
            if item.name not in _META_FIELDS
            and getattr(self, item.name) is not None
        }


def parse_edit(
    instruction: str,
    request: ComparisonRequest,
    options: PlanOptions,
    deepseek: DeepSeekConfig | None = None,
    *,
    timeout: float = 20.0,
    context: AgentContext | None = None,
) -> EditIntent:
    """Parse an instruction with DeepSeek when available, then fall back to rules."""
    instruction = (instruction or "").strip()
    if not instruction:
        return EditIntent(
            clarification="请输入想修改的条件。",
            source="rules",
            attempts=0,
            latency_ms=0.0,
        )

    fallback_reason = None
    if deepseek is not None:
        intent, failure = _deepseek_edit(
            instruction, request, options, deepseek, timeout, context
        )
        if intent is not None:
            return intent
        fallback_reason = failure
    else:
        fallback_reason = "未配置 DeepSeek"

    ruled = _rule_edit(instruction)
    return replace(
        ruled,
        fallback_reason=fallback_reason,
        attempts=0,
        latency_ms=0.0,
    )


def intent_from_mapping(changes: dict[str, Any]) -> EditIntent:
    """Validate structured edits sent by the web client."""
    if not isinstance(changes, dict):
        raise ValueError("结构化修改应为对象。")
    allowed = {
        item.name
        for item in fields(EditIntent)
        if item.name not in _META_FIELDS
    }
    unknown = sorted(set(changes) - allowed)
    if unknown:
        raise ValueError(f"不支持修改这些字段：{', '.join(unknown)}。")
    return _intent_from_dict(
        changes,
        source="structured",
        default_clarification=False,
        strict=True,
    )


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


class _DeepSeekCallError(RuntimeError):
    """A model call failed before any usable JSON could be read."""


def _deepseek_edit(
    instruction: str,
    request: ComparisonRequest,
    options: PlanOptions,
    config: DeepSeekConfig,
    timeout: float,
    context: AgentContext | None,
) -> tuple[EditIntent | None, str | None]:
    messages = [
        {"role": "system", "content": _SYSTEM_PROMPT},
        {
            "role": "user",
            "content": json.dumps(
                {
                    "当前条件": _conditions(request, options, context),
                    "用户指令": instruction,
                },
                ensure_ascii=False,
            ),
        },
    ]
    started = time.perf_counter()
    last_error = None

    for attempt in range(1, 3):
        payload = {
            "model": config.model,
            "messages": messages,
            "temperature": 0,
            "response_format": {"type": "json_object"},
            "stream": False,
            "max_tokens": 500,
        }
        try:
            content, usage = _call_deepseek(payload, config, timeout)
        except _DeepSeekCallError as error:
            return None, str(error)

        try:
            parsed = _load_json_object(content)
            intent = _intent_from_dict(
                parsed,
                source="deepseek",
                default_clarification=True,
                strict=True,
            )
        except ValueError as error:
            last_error = str(error)
            messages.append({"role": "assistant", "content": content[:2000]})
            messages.append(
                {
                    "role": "user",
                    "content": (
                        f"上一次输出无法解析：{last_error}。"
                        "请严格按要求只输出 JSON 对象。"
                    ),
                }
            )
            continue

        latency_ms = round((time.perf_counter() - started) * 1000, 1)
        return (
            replace(
                intent,
                source="deepseek",
                model=config.model,
                latency_ms=latency_ms,
                attempts=attempt,
                prompt_tokens=_usage_int(usage.get("prompt_tokens")),
                completion_tokens=_usage_int(usage.get("completion_tokens")),
            ),
            None,
        )

    return None, f"模型输出不合法：{last_error or '未知错误'}"


def _call_deepseek(
    payload: dict[str, Any], config: DeepSeekConfig, timeout: float
) -> tuple[str, dict[str, Any]]:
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
    except HTTPError as error:
        status = error.code
        error.close()
        raise _DeepSeekCallError(f"模型请求失败（HTTP {status}）") from None
    except (OSError, HTTPException):
        raise _DeepSeekCallError("模型请求失败（网络或超时）") from None
    except ValueError:
        raise _DeepSeekCallError("模型响应无法读取") from None

    try:
        content = data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        raise _DeepSeekCallError("模型响应缺少内容") from None
    if not isinstance(content, str):
        raise _DeepSeekCallError("模型响应缺少内容")

    usage = data.get("usage")
    return content, usage if isinstance(usage, dict) else {}


def _usage_int(value: Any) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _conditions(
    request: ComparisonRequest,
    options: PlanOptions,
    context: AgentContext | None = None,
) -> dict[str, Any]:
    now = context.current_time if context and context.current_time else datetime.now()
    data: dict[str, Any] = {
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
        "当前时间": now.strftime("%Y-%m-%d %H:%M"),
        "时区": "本地时区",
    }
    if context is not None:
        data["当前方案"] = [asdict(plan) for plan in context.plans]
        data["已选方案"] = context.selected_plan_id
        data["最近对话"] = [
            {
                "用户": turn.instruction,
                "已应用": turn.changes,
                "澄清": turn.clarification,
                "回答": turn.answer,
            }
            for turn in context.recent_turns
        ]
        data["待回答的澄清"] = context.pending_clarification
    else:
        data["当前方案"] = []
        data["已选方案"] = None
        data["最近对话"] = []
        data["待回答的澄清"] = None
    return data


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
    strict: bool = False,
) -> EditIntent:
    if strict:
        unknown = sorted(set(data) - _OUTPUT_FIELDS)
        if unknown:
            raise ValueError(f"不支持的字段：{', '.join(unknown)}。")

    fixed = data.get("fixed")
    if fixed is not None and not isinstance(fixed, bool):
        raise ValueError("fixed 应为布尔值。")

    intent = EditIntent(
        mode_a=_optional_mode(data, "mode_a"),
        mode_b=_optional_mode(data, "mode_b"),
        dining=_optional_preference(data, "dining"),
        activity=_optional_preference(data, "activity"),
        budget_yuan=_optional_number(data, "budget_yuan"),
        max_one_way_minutes=_optional_integer(data, "max_one_way_minutes"),
        meet_time=_optional_datetime(data, "meet_time"),
        preferred=_optional_text(data, "preferred"),
        fixed=fixed,
        candidates=_optional_candidates(data, "candidates"),
        clarification=_optional_text(data, "clarification"),
        answer=_optional_text(data, "answer"),
        source=source,
    )
    if (
        default_clarification
        and not intent.changes()
        and not intent.clarification
        and not intent.answer
    ):
        return replace(
            intent,
            clarification="没有识别到需要修改的条件，请换一种说法。",
        )
    return intent


def _optional_mode(data: dict[str, Any], key: str) -> TravelMode | None:
    value = data.get(key)
    if value is None:
        return None
    mode = _mode(value)
    if mode is None:
        raise ValueError(f"{key} 不合法。")
    return mode


def _optional_text(data: dict[str, Any], key: str) -> str | None:
    value = data.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{key} 应为字符串。")
    value = value.strip()
    return value or None


def _optional_preference(data: dict[str, Any], key: str) -> str | None:
    value = _optional_text(data, key)
    if value is not None and value.startswith(("非", "不")):
        raise ValueError(
            f"{key} 不应使用否定值；请返回正向偏好或 clarification。"
        )
    return value


def _optional_number(data: dict[str, Any], key: str) -> float | None:
    value = data.get(key)
    if value is None:
        return None
    number = _number(value)
    if number is None:
        raise ValueError(f"{key} 应为非负数字。")
    return number


def _optional_integer(data: dict[str, Any], key: str) -> int | None:
    value = data.get(key)
    if value is None:
        return None
    number = _integer(value)
    if number is None:
        raise ValueError(f"{key} 应为非负整数。")
    return number


def _optional_datetime(data: dict[str, Any], key: str) -> datetime | None:
    value = data.get(key)
    if value is None:
        return None
    parsed = _datetime(value)
    if parsed is None:
        raise ValueError(f"{key} 应为 YYYY-MM-DD HH:MM 格式的时间。")
    return parsed


def _optional_candidates(
    data: dict[str, Any], key: str
) -> tuple[str, ...] | None:
    value = data.get(key)
    if value is None:
        return None
    if not isinstance(value, list):
        raise ValueError(f"{key} 应为字符串数组。")
    candidates = []
    for item in value:
        if not isinstance(item, str):
            raise ValueError(f"{key} 应为字符串数组。")
        item = item.strip()
        if item:
            candidates.append(item)
    return tuple(candidates)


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
