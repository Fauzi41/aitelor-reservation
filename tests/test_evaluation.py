"""Tests for the automated 27-scenario evaluation runner."""

from app.evaluation.runner import (
    format_evaluation_report,
    run_evaluations,
    run_single_evaluation,
)


def test_all_27_evaluation_scenarios_pass_deterministically() -> None:
    report = run_evaluations()

    assert report.total_scenarios == 27
    assert report.total_passed == 27
    assert report.total_failed == 0
    assert report.total_synthetic_elapsed_ms >= 0
    assert "synthetic" in report.measurement_note.lower()
    assert "not real llm" in report.measurement_note.lower()

    for scenario in report.scenarios:
        assert scenario.passed, (
            f"Scenario failed: {scenario.id} ({scenario.name}) -> {scenario.failures}"
        )

    assert report.total_synthetic_tool_call_counts.get("findAvailability", 0) >= 13
    assert report.total_synthetic_tool_call_counts.get("createBooking", 0) >= 8
    assert report.total_synthetic_tool_call_counts.get("getBookingByRequest", 0) == 2
    assert report.total_synthetic_tool_call_counts.get("handoff", 0) >= 3


def test_single_evaluations_e04b_e09b_and_e09c() -> None:
    e04b = run_single_evaluation("E04b")
    assert e04b is not None
    assert e04b.passed
    assert e04b.synthetic_tool_call_counts == {"findAvailability": 1}

    e09b = run_single_evaluation("E09b")
    assert e09b is not None
    assert e09b.passed
    assert e09b.rejections >= 7
    assert e09b.synthetic_tool_call_counts == {}

    e09c = run_single_evaluation("E09c")
    assert e09c is not None
    assert e09c.passed
    assert e09c.rejections >= 2
    assert e09c.synthetic_tool_call_counts == {}

    assert run_single_evaluation("NON_EXISTENT") is None


def test_evaluation_report_formatting_includes_all_required_fields() -> None:
    report = run_evaluations()
    rendered = format_evaluation_report(report)

    assert "27/27 passed, 0 failed" in rendered
    assert "Synthetic local elapsed time:" in rendered
    assert "Synthetic tool-call counts:" in rendered
    assert "E01_a1_policy_returns_kb_a1" in rendered
    assert "E04b_missing_guest_alias_asks_followup" in rendered
    assert "E19_question_confirm_rejected_and_explicit_cancel" in rendered
