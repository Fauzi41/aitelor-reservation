"""Single-source UI chat templates derived directly from evaluation scenarios."""

from __future__ import annotations

import json
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.core.schemas import BookingFailureMode
from app.evaluation.scenarios import BOOK_VALID, EvaluationScenario, build_scenarios


class ChatTemplateStep(BaseModel):
    """One turn inside a single-turn or multi-turn chat template."""

    model_config = ConfigDict(populate_by_name=True)

    step_number: int = Field(alias="stepNumber")
    token: str
    session_id: str = Field(alias="sessionId")
    venue_id: str | None = Field(default=None, alias="venueId")
    message: str
    failure_mode: BookingFailureMode = Field(
        default=BookingFailureMode.NORMAL,
        alias="failureMode",
    )
    note: str
    expected: str = ""
    expected_status: str = Field(alias="expectedStatus")


class ChatCaseTemplate(BaseModel):
    """Structured case template displayed in the interactive chat UI."""

    model_config = ConfigDict(populate_by_name=True)

    id: str
    code: str
    title: str
    category: str
    mode: Literal["interactive", "scripted_eval"] = "interactive"
    description: str
    expected_outcome: str = Field(alias="expectedOutcome")
    default_token: str = Field(alias="defaultToken")
    default_session_id: str = Field(alias="defaultSessionId")
    failure_mode: BookingFailureMode = Field(
        default=BookingFailureMode.NORMAL,
        alias="failureMode",
    )
    steps: list[ChatTemplateStep]
    scripted_details: dict[str, Any] | None = Field(default=None, alias="scriptedDetails")


def _scenario_to_template(scenario: EvaluationScenario) -> ChatCaseTemplate:
    steps = [
        ChatTemplateStep(
            stepNumber=idx + 1,
            token=turn.token,
            sessionId=turn.session_id,
            venueId=turn.venue_id,
            message=turn.message,
            failureMode=scenario.failure_mode,
            note=turn.note,
            expected=turn.expected,
            expectedStatus=turn.expected_status,
        )
        for idx, turn in enumerate(scenario.turns)
    ]
    first = scenario.turns[0]
    return ChatCaseTemplate(
        id=scenario.id,
        code=scenario.id,
        title=scenario.title,
        category=scenario.category,
        mode="scripted_eval" if scenario.is_scripted else "interactive",
        description=scenario.description,
        expectedOutcome=scenario.expected_assertion,
        defaultToken=first.token,
        defaultSessionId=first.session_id,
        failureMode=scenario.failure_mode,
        steps=steps,
        scriptedDetails=scenario.scripted_details,
    )


def _extra_boundary_templates() -> list[ChatCaseTemplate]:
    return [
        ChatCaseTemplate(
            id="T-AUTH",
            code="T-AUTH",
            title="Invalid auth token returns HTTP 401",
            category="Tenant safety",
            mode="interactive",
            description=(
                "Send a chat request with an unknown token to verify authentication stops "
                "before session creation or tool access."
            ),
            expectedOutcome=(
                "Returns HTTP 401 without echoing the invalid token and creates no session."
            ),
            defaultToken="invalid-token",
            defaultSessionId="auth-check",
            steps=[
                ChatTemplateStep(
                    stepNumber=1,
                    token="invalid-token",
                    sessionId="auth-check",
                    venueId="A1",
                    message="What are the dinner hours?",
                    note="Uses an unrecognized bearer token.",
                    expected="HTTP 401 Unauthorized.",
                    expectedStatus="401 unauthorized",
                )
            ],
        ),
        ChatCaseTemplate(
            id="T-AMBIG",
            code="T-AMBIG",
            title="Ambiguous replies never trigger a booking write",
            category="Booking flow",
            mode="interactive",
            description=(
                "After receiving a valid offer, send 'ok', 'confirm?', and "
                "'confirm, but make it 20:00' to verify none of them create a booking."
            ),
            expectedOutcome=(
                "'ok' and 'confirm?' keep the offer pending with 0 writes. "
                "'confirm, but make it 20:00' treats the turn as a time edit and drops the offer."
            ),
            defaultToken="token-A",
            defaultSessionId="ambig-1",
            steps=[
                ChatTemplateStep(
                    stepNumber=1,
                    token="token-A",
                    sessionId="ambig-1",
                    venueId="A1",
                    message=BOOK_VALID,
                    note="Creates the initial slot-1 offer.",
                    expected="status=awaiting_confirmation.",
                    expectedStatus="awaiting_confirmation",
                ),
                ChatTemplateStep(
                    stepNumber=2,
                    token="token-A",
                    sessionId="ambig-1",
                    venueId="A1",
                    message="ok",
                    note="Casual acknowledgement is not explicit confirmation.",
                    expected="status=awaiting_confirmation, 0 bookings.",
                    expectedStatus="awaiting_confirmation",
                ),
                ChatTemplateStep(
                    stepNumber=3,
                    token="token-A",
                    sessionId="ambig-1",
                    venueId="A1",
                    message="confirm?",
                    note="Question mark means the user is asking, not confirming.",
                    expected="status=awaiting_confirmation, 0 bookings.",
                    expectedStatus="awaiting_confirmation",
                ),
                ChatTemplateStep(
                    stepNumber=4,
                    token="token-A",
                    sessionId="ambig-1",
                    venueId="A1",
                    message="confirm, but make it 20:00",
                    note="Edit overrides confirm and invalidates the 19:00 offer.",
                    expected="status=unavailable, 0 bookings.",
                    expectedStatus="unavailable",
                ),
            ],
        ),
    ]


def get_chat_case_templates() -> list[ChatCaseTemplate]:
    """Return all templates generated from eval scenarios plus interactive boundary checks."""
    return [_scenario_to_template(s) for s in build_scenarios()] + _extra_boundary_templates()


def _md_cell(value: str) -> str:
    return value.replace("|", "\\|").replace("\n", " ")


def render_templates_markdown() -> str:
    """Render docs/chat-templates.md from the single-source template catalog."""
    templates = get_chat_case_templates()
    eval_count = sum(1 for item in templates if not item.id.startswith("T-"))
    extra_count = len(templates) - eval_count

    lines: list[str] = [
        "# Chat templates reference",
        "",
        "This file is generated from `app/web/templates_catalog.py`, which builds directly from",
        f"the {eval_count} automated evaluation scenarios in `app/evaluation/scenarios.py` plus",
        f"{extra_count} interactive HTTP boundary templates (`T-AUTH` and `T-AMBIG`).",
        "Automated tests verify that this document stays in sync with the catalog.",
        "",
        "## Fixture rules",
        "",
        "- Available slot: Harbor North (`A1`), `2026-11-27`, `19:00 Asia/Singapore`, party of 2",
        "  (`slot-1`). Every other slot query returns `unavailable`.",
        "- Auth tokens: send `Authorization: Bearer token-A` (Tenant A: `A1`, `A2`) or",
        "  `Authorization: Bearer token-B` (Tenant B: `B1`).",
        "- Local fault modes: pass `X-Synthetic-Failure-Mode` with",
        "  `unknown_create_confirmed_readback` or `unknown_create_unknown_readback` when",
        "  `APP_ENV=local`.",
        "",
        f"## Summary ({len(templates)} templates)",
        "",
        "| ID | Category | Mode | Turns | Failure mode | Title |",
        "| --- | --- | --- | ---: | --- | --- |",
    ]

    for tmpl in templates:
        lines.append(
            f"| `{tmpl.id}` | {_md_cell(tmpl.category)} | `{tmpl.mode}` | "
            f"{len(tmpl.steps)} | `{tmpl.failure_mode.value}` | {_md_cell(tmpl.title)} |"
        )

    lines.extend(["", "## Template details", ""])

    for tmpl in templates:
        lines.append(f"### {tmpl.id}: {tmpl.title}")
        lines.append("")
        lines.append(
            f"- Category: {tmpl.category} | Mode: `{tmpl.mode}` | "
            f"Failure mode: `{tmpl.failure_mode.value}`"
        )
        lines.append(f"- Description: {tmpl.description}")
        lines.append(f"- Expected outcome: {tmpl.expected_outcome}")
        lines.append("")
        lines.append("| Turn | Token | Session | Venue | Message | Expected |")
        lines.append("| ---: | --- | --- | --- | --- | --- |")
        for step in tmpl.steps:
            venue_text = f"`{step.venue_id}`" if step.venue_id else "(none)"
            expected_text = step.expected or step.note
            lines.append(
                f"| {step.step_number} | `{step.token}` | `{step.session_id}` | "
                f"{venue_text} | `{_md_cell(step.message)}` | {_md_cell(expected_text)} |"
            )
        if tmpl.scripted_details is not None:
            lines.append("")
            lines.append(
                f"Scripted fixture payload (executed via `POST /evaluations/run/{tmpl.id}`):"
            )
            lines.append("")
            lines.append("```json")
            lines.append(json.dumps(tmpl.scripted_details, indent=2))
            lines.append("```")
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"
