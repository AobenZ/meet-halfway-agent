"""Offline evaluation for natural-language plan edits."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from .agent import AgentContext, parse_edit
from .config import DeepSeekConfig
from .planning import PlanOptions
from .service import ComparisonRequest


@dataclass(frozen=True)
class EvalCase:
    instruction: str
    expected: dict[str, Any]
    expect_clarification: bool = False
    expect_answer: bool = False
    llm_only: bool = False


@dataclass
class EvalMetrics:
    total: int = 0
    exact_matches: int = 0
    field_matches: int = 0
    field_total: int = 0
    clarification_matches: int = 0
    clarification_total: int = 0
    answer_matches: int = 0
    answer_total: int = 0
    sources: dict[str, int] = field(default_factory=dict)
    latencies_ms: list[float] = field(default_factory=list)
    failures: list[str] = field(default_factory=list)

    @property
    def exact_accuracy(self) -> float:
        return self.exact_matches / self.total if self.total else 0.0

    @property
    def field_accuracy(self) -> float:
        return self.field_matches / self.field_total if self.field_total else 0.0

    @property
    def average_latency_ms(self) -> float:
        return sum(self.latencies_ms) / len(self.latencies_ms) if self.latencies_ms else 0.0

    @property
    def p95_latency_ms(self) -> float:
        if not self.latencies_ms:
            return 0.0
        ordered = sorted(self.latencies_ms)
        index = min(len(ordered) - 1, int(len(ordered) * 0.95))
        return ordered[index]

    def as_dict(self) -> dict[str, Any]:
        return {
            "total": self.total,
            "exact_matches": self.exact_matches,
            "exact_accuracy": round(self.exact_accuracy, 3),
            "field_matches": self.field_matches,
            "field_total": self.field_total,
            "field_accuracy": round(self.field_accuracy, 3),
            "clarification_matches": self.clarification_matches,
            "clarification_total": self.clarification_total,
            "answer_matches": self.answer_matches,
            "answer_total": self.answer_total,
            "sources": self.sources,
            "average_latency_ms": round(self.average_latency_ms, 1),
            "p95_latency_ms": round(self.p95_latency_ms, 1),
            "failures": self.failures,
        }


def load_cases(path: str | Path) -> list[EvalCase]:
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(raw, list):
        raise ValueError("评测用例应为 JSON 数组。")
    cases = []
    for item in raw:
        if not isinstance(item, dict):
            raise ValueError("每条评测用例应为对象。")
        instruction = item.get("instruction")
        expected = item.get("expected", {})
        if not isinstance(instruction, str) or not instruction.strip():
            raise ValueError("评测用例缺少 instruction。")
        if not isinstance(expected, dict):
            raise ValueError("expected 应为对象。")
        cases.append(
            EvalCase(
                instruction=instruction.strip(),
                expected=expected,
                expect_clarification=bool(item.get("expect_clarification", False)),
                expect_answer=bool(item.get("expect_answer", False)),
                llm_only=bool(item.get("llm_only", False)),
            )
        )
    return cases


def run_cases(
    cases: list[EvalCase],
    request: ComparisonRequest,
    options: PlanOptions,
    *,
    deepseek: DeepSeekConfig | None = None,
    context: AgentContext | None = None,
) -> EvalMetrics:
    """Run cases through the current parser and compare structured changes."""
    metrics = EvalMetrics()
    for case in cases:
        if case.llm_only and deepseek is None:
            continue

        started = time.perf_counter()
        intent = parse_edit(
            case.instruction,
            request,
            options,
            deepseek,
            context=context,
        )
        latency_ms = (time.perf_counter() - started) * 1000
        actual = _normalize(intent.changes())
        expected = _normalize(case.expected)

        metrics.total += 1
        metrics.latencies_ms.append(latency_ms)
        metrics.sources[intent.source] = metrics.sources.get(intent.source, 0) + 1

        exact = actual == expected
        if case.expect_clarification:
            metrics.clarification_total += 1
            matched = intent.clarification is not None
            metrics.clarification_matches += 1 if matched else 0
            exact = exact and matched
        if case.expect_answer:
            metrics.answer_total += 1
            matched = intent.answer is not None
            metrics.answer_matches += 1 if matched else 0
            exact = exact and matched

        for key, value in expected.items():
            metrics.field_total += 1
            if actual.get(key) == value:
                metrics.field_matches += 1
        if exact:
            metrics.exact_matches += 1
        else:
            metrics.failures.append(
                f"{case.instruction} | 期望 {expected} | 实际 {actual}"
                + (
                    f" | 澄清 {intent.clarification}"
                    if case.expect_clarification
                    else ""
                )
            )
    return metrics


def format_metrics(name: str, metrics: EvalMetrics) -> str:
    sources = ", ".join(
        f"{source}={count}" for source, count in sorted(metrics.sources.items())
    )
    lines = [
        (
            f"{name}: {metrics.exact_matches}/{metrics.total} 全对 "
            f"({metrics.exact_accuracy:.1%})，字段 "
            f"{metrics.field_matches}/{metrics.field_total} "
            f"({metrics.field_accuracy:.1%})，澄清 "
            f"{metrics.clarification_matches}/{metrics.clarification_total}，"
            f"回答 {metrics.answer_matches}/{metrics.answer_total}"
        ),
        (
            f"  来源：{sources or '无'}；平均 {metrics.average_latency_ms:.0f} ms，"
            f"p95 {metrics.p95_latency_ms:.0f} ms"
        ),
    ]
    if metrics.failures:
        lines.append("  失败样例：")
        lines.extend(f"  - {failure}" for failure in metrics.failures[:5])
    return "\n".join(lines)


def _normalize(changes: dict[str, Any]) -> dict[str, Any]:
    normalized: dict[str, Any] = {}
    for key, value in changes.items():
        if isinstance(value, datetime):
            normalized[key] = value.strftime("%Y-%m-%d %H:%M")
        elif isinstance(value, tuple):
            normalized[key] = list(value)
        else:
            normalized[key] = value
    return normalized
