"""Automated deterministic evaluation runner and report formatter."""

from __future__ import annotations

import time
from collections import Counter
from typing import Any

from pydantic import BaseModel, Field

from app.evaluation.scenarios import EvaluationScenario, build_scenarios


class ScenarioReport(BaseModel):
    """Structured outcome for a single evaluation scenario."""

    id: str
    name: str
    title: str
    input_summary: str
    expected_assertion: str
    actual_outcome: str
    passed: bool
    rejections: int = 0
    failures: list[str] = Field(default_factory=list)
    synthetic_elapsed_ms: float
    synthetic_tool_call_counts: dict[str, int] = Field(default_factory=dict)
    turns: list[dict[str, Any]] = Field(default_factory=list)


class EvaluationReport(BaseModel):
    """Aggregate report across all deterministic synthetic scenarios."""

    scenarios: list[ScenarioReport]
    total_scenarios: int
    total_passed: int
    total_failed: int
    total_synthetic_elapsed_ms: float
    total_synthetic_tool_call_counts: dict[str, int]
    measurement_note: str = (
        "Synthetic local measurement using FakeModelAdapter and in-memory tools; "
        "not real LLM provider performance or production latency."
    )


def _run_scenario(scenario: EvaluationScenario) -> ScenarioReport:
    start = time.perf_counter()
    outcome = scenario.run()
    elapsed_ms = round((time.perf_counter() - start) * 1000, 3)
    return ScenarioReport(
        id=scenario.id,
        name=scenario.name,
        title=scenario.title,
        input_summary=scenario.input_summary,
        expected_assertion=scenario.expected_assertion,
        actual_outcome=outcome.actual_outcome,
        passed=outcome.passed,
        rejections=outcome.rejections,
        failures=outcome.failures,
        synthetic_elapsed_ms=elapsed_ms,
        synthetic_tool_call_counts=outcome.tool_call_counts,
        turns=outcome.turn_responses,
    )


def run_single_evaluation(case_id: str) -> ScenarioReport | None:
    """Run one evaluation scenario by its short ID (e.g., E09b or E09c)."""
    for scenario in build_scenarios():
        if scenario.id == case_id or scenario.name == case_id:
            return _run_scenario(scenario)
    return None


def run_evaluations() -> EvaluationReport:
    """Execute all deterministic evaluation scenarios with isolated state per scenario."""
    scenarios = build_scenarios()
    results: list[ScenarioReport] = []
    aggregate_tools: Counter[str] = Counter()

    suite_start = time.perf_counter()
    for scenario in scenarios:
        report = _run_scenario(scenario)
        aggregate_tools.update(report.synthetic_tool_call_counts)
        results.append(report)

    total_elapsed_ms = round((time.perf_counter() - suite_start) * 1000, 3)
    total_passed = sum(1 for item in results if item.passed)
    total_failed = len(results) - total_passed

    return EvaluationReport(
        scenarios=results,
        total_scenarios=len(results),
        total_passed=total_passed,
        total_failed=total_failed,
        total_synthetic_elapsed_ms=total_elapsed_ms,
        total_synthetic_tool_call_counts=dict(sorted(aggregate_tools.items())),
    )


def format_evaluation_report(report: EvaluationReport) -> str:
    """Render an evaluation report as readable plain text for CLI output."""
    lines: list[str] = [
        "AITELOR Reservation Assistant - Synthetic Evaluation Report",
        "=" * 64,
    ]
    for item in report.scenarios:
        status = "PASS" if item.passed else "FAIL"
        lines.append(
            f"[{status}] {item.id} ({item.name}) [{item.synthetic_elapsed_ms:.3f} ms, "
            f"rej={item.rejections}]"
        )
        lines.append(f"  Input:    {item.input_summary}")
        lines.append(f"  Expected: {item.expected_assertion}")
        lines.append(f"  Actual:   {item.actual_outcome}")
        lines.append(f"  Tools:    {item.synthetic_tool_call_counts}")
        if item.failures:
            lines.append(f"  Failures: {item.failures}")

    lines.append("=" * 64)
    lines.append(
        f"Summary: {report.total_passed}/{report.total_scenarios} passed, "
        f"{report.total_failed} failed"
    )
    lines.append(f"Synthetic local elapsed time: {report.total_synthetic_elapsed_ms:.3f} ms")
    lines.append(f"Synthetic tool-call counts:   {report.total_synthetic_tool_call_counts}")
    lines.append(f"Note: {report.measurement_note}")
    return "\n".join(lines)
