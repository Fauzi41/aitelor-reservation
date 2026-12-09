"""Integration tests for FastAPI endpoints, dark 4-tab UI, templates, and Typer CLI."""

import json
from pathlib import Path

from fastapi.testclient import TestClient
from typer.testing import CliRunner

from app.agent.assistant import ReservationAssistant
from app.cli.main import app as cli_app
from app.knowledge.documents import load_knowledge_documents
from app.knowledge.retriever import KnowledgeRetriever
from app.main import create_app
from app.storage.repository import StateRepository
from app.web.templates_catalog import render_templates_markdown


def _make_client() -> TestClient:
    assistant = ReservationAssistant(repository=StateRepository(state_path=None))
    return TestClient(create_app(assistant=assistant))


def test_health_and_openapi_docs_are_available() -> None:
    client = _make_client()

    health = client.get("/health")
    assert health.status_code == 200
    assert health.json() == {
        "status": "ok",
        "timezone": "Asia/Singapore",
        "fixtureDate": "2026-11-27",
    }

    docs = client.get("/docs")
    assert docs.status_code == 200


def test_chat_state_and_reset_require_valid_bearer_token() -> None:
    client = _make_client()

    assert client.post("/chat", json={"sessionId": "s1", "message": "Hello"}).status_code == 401
    assert client.get("/state").status_code == 401
    assert client.post("/reset").status_code == 401
    assert client.post("/knowledge/reload").status_code == 401

    bad_auth = client.post(
        "/chat",
        headers={"Authorization": "Bearer token-INVALID"},
        json={"sessionId": "s1", "message": "Hello"},
    )
    assert bad_auth.status_code == 401
    assert "token-INVALID" not in bad_auth.text


def test_fastapi_full_booking_flow_session_isolation_state_and_reset() -> None:
    client = _make_client()
    headers_a = {"Authorization": "Bearer token-A"}
    headers_b = {"Authorization": "Bearer token-B"}

    r1 = client.post(
        "/chat",
        headers=headers_a,
        json={"sessionId": "session-001", "message": "I want to book Harbor North for two people."},
    )
    assert r1.status_code == 200
    assert r1.json()["actionStatus"] == "collecting_information"

    r2 = client.post(
        "/chat",
        headers=headers_a,
        json={"sessionId": "session-001", "message": "November 27, 2026 at 19:00."},
    )
    assert r2.status_code == 200
    assert r2.json()["actionStatus"] == "collecting_information"

    r2b = client.post(
        "/chat",
        headers=headers_a,
        json={"sessionId": "session-001", "message": "Alice"},
    )
    assert r2b.status_code == 200
    body2 = r2b.json()
    assert body2["actionStatus"] == "awaiting_confirmation"
    assert body2["sourceDocumentIds"] == ["KB-A1"]
    assert body2["proposedBooking"]["slotId"] == "slot-1"
    assert body2["proposedBooking"]["guestAlias"] == "Alice"

    # Tenant B reusing session-001 cannot inspect or confirm Tenant A's session
    assert client.get("/sessions/session-001", headers=headers_b).status_code == 404

    b_chat = client.post(
        "/chat",
        headers=headers_b,
        json={"sessionId": "session-001", "message": "Yes."},
    )
    assert b_chat.status_code == 200
    assert b_chat.json()["actionStatus"] != "booking_created"
    assert b_chat.json()["bookingId"] is None

    # Tenant A confirms and gets booking-1
    r3 = client.post(
        "/chat",
        headers=headers_a,
        json={"sessionId": "session-001", "message": "Yes."},
    )
    assert r3.status_code == 200
    assert r3.json()["actionStatus"] == "booking_created"
    assert r3.json()["bookingId"] == "booking-1"

    # /state is strictly tenant-isolated
    state_a = client.get("/state", headers=headers_a)
    state_b = client.get("/state", headers=headers_b)
    assert state_a.status_code == 200 and state_b.status_code == 200
    assert state_a.json()["tenantId"] == "A"
    assert state_a.json()["toolCounts"].get("createBooking") == 1
    assert state_b.json()["tenantId"] == "B"
    assert state_b.json()["toolCounts"] == {}

    # Resetting Tenant A's session leaves Tenant B's session untouched
    assert client.post("/sessions/session-001/reset", headers=headers_a).status_code == 200
    assert client.get("/sessions/session-001", headers=headers_a).status_code == 404
    assert client.get("/sessions/session-001", headers=headers_b).status_code == 200


def test_cli_interactive_chat_evaluate_and_reset(tmp_path: Path) -> None:
    runner = CliRunner()
    state_file = tmp_path / "cli_state.json"

    help_res = runner.invoke(cli_app, ["--help"])
    assert help_res.exit_code == 0
    assert "chat" in help_res.output
    assert "evaluate" in help_res.output
    assert "reset" in help_res.output

    bad_res = runner.invoke(cli_app, ["chat", "--token", "token-BAD", "--in-memory"])
    assert bad_res.exit_code == 1
    assert "token-BAD" not in bad_res.output

    transcript = (
        "I want to book Harbor North for 2 people.\n"
        "November 27, 2026 at 19:00.\n"
        "Alice\n"
        "Yes.\n"
        "exit\n"
    )
    chat_res = runner.invoke(
        cli_app,
        ["chat", "--token", "token-A", "--state-file", str(state_file)],
        input=transcript,
    )
    assert chat_res.exit_code == 0
    assert "Authenticated as: Tenant A" in chat_res.output
    assert "What guest name or alias should the booking be under?" in chat_res.output
    assert "A table is available." in chat_res.output
    assert "Guest: Alice" in chat_res.output
    assert "Booking ID: booking-1" in chat_res.output
    assert state_file.exists()

    reset_res = runner.invoke(cli_app, ["reset", "--state-file", str(state_file)])
    assert reset_res.exit_code == 0
    assert not state_file.exists()

    eval_res = runner.invoke(cli_app, ["evaluate"])
    assert eval_res.exit_code == 0
    assert "27/27 passed, 0 failed" in eval_res.output


def test_chat_ui_templates_eval_endpoints_and_local_failure_headers() -> None:
    client = _make_client()

    ui_resp = client.get("/")
    assert ui_resp.status_code == 200
    assert "AITELOR Reservation Assistant" in ui_resp.text
    assert 'id="tab-templates"' in ui_resp.text
    assert 'id="tab-trace"' in ui_resp.text
    assert 'id="tab-handoffs"' in ui_resp.text
    assert 'id="tab-evals"' in ui_resp.text
    assert 'id="venueSelect"' in ui_resp.text
    assert 'id="reloadKnowledgeBtn"' in ui_resp.text

    tpl_resp = client.get("/templates")
    assert tpl_resp.status_code == 200
    templates = tpl_resp.json()
    assert len(templates) == 29
    ids = {item["id"] for item in templates}
    for required_id in (
        "E01",
        "E04b",
        "E07b",
        "E07c",
        "E09b",
        "E09c",
        "E16",
        "E19",
        "T-AUTH",
        "T-AMBIG",
    ):
        assert required_id in ids

    eval_resp = client.post("/evaluations/run")
    assert eval_resp.status_code == 200
    eval_body = eval_resp.json()
    assert eval_body["total_scenarios"] == 27
    assert eval_body["total_passed"] == 27
    assert eval_body["total_failed"] == 0

    single_b = client.post("/evaluations/run/E09b")
    assert single_b.status_code == 200
    assert single_b.json()["passed"] is True
    assert single_b.json()["rejections"] >= 7

    single_c = client.post("/evaluations/run/E09c")
    assert single_c.status_code == 200
    assert single_c.json()["passed"] is True
    assert single_c.json()["rejections"] >= 2

    assert client.post("/evaluations/run/UNKNOWN").status_code == 404

    # Invalid failure mode header returns 422
    bad_mode = client.post(
        "/chat",
        headers={
            "Authorization": "Bearer token-A",
            "X-Synthetic-Failure-Mode": "invalid_mode",
        },
        json={"sessionId": "ui-bad-mode", "message": "Hello"},
    )
    assert bad_mode.status_code == 422


def test_every_ui_template_executes_cleanly_end_to_end() -> None:
    client = _make_client()
    templates = client.get("/templates").json()

    for tpl in templates:
        if tpl["mode"] == "scripted_eval":
            res = client.post(f"/evaluations/run/{tpl['id']}")
            assert res.status_code == 200
            assert res.json()["passed"] is True, f"Scripted template {tpl['id']} failed"
            continue

        tpl_client = _make_client()
        for step in tpl["steps"]:
            headers = {"Authorization": f"Bearer {step['token']}"}
            if step["failureMode"] != "normal":
                headers["X-Synthetic-Failure-Mode"] = step["failureMode"]
            payload = {"sessionId": step["sessionId"], "message": step["message"]}
            if step.get("venueId"):
                payload["venueId"] = step["venueId"]

            res = tpl_client.post("/chat", headers=headers, json=payload)
            if tpl["id"] == "T-AUTH":
                assert res.status_code == 401
                assert "invalid-token" not in res.text
            else:
                assert res.status_code == 200, f"{tpl['id']} step {step['stepNumber']} failed"
                body = res.json()
                assert "synthetic-example-only" not in body["answer"].lower()
                assert body["actionStatus"] == step["expectedStatus"], (
                    f"{tpl['id']} step {step['stepNumber']}: expected {step['expectedStatus']}, "
                    f"got {body['actionStatus']}"
                )


def test_docs_chat_templates_md_is_up_to_date() -> None:
    doc_path = Path("docs/chat-templates.md")
    assert doc_path.exists(), "docs/chat-templates.md must be generated from templates_catalog.py"
    assert doc_path.read_text(encoding="utf-8") == render_templates_markdown()


def test_reload_knowledge_updates_retrieval_and_policy_safely(tmp_path: Path) -> None:
    kb_file = tmp_path / "knowledge_base.json"
    original_docs = [doc.model_dump(by_alias=True) for doc in load_knowledge_documents()]
    kb_file.write_text(json.dumps(original_docs, indent=2), encoding="utf-8")

    retriever = KnowledgeRetriever(kb_path=kb_file)
    assistant = ReservationAssistant(
        repository=StateRepository(state_path=None), retriever=retriever
    )
    client = TestClient(create_app(assistant=assistant))
    headers_a = {"Authorization": "Bearer token-A"}

    before = client.post(
        "/chat",
        headers=headers_a,
        json={"sessionId": "kb-reload", "venueId": "A1", "message": "What are the dinner hours?"},
    )
    assert before.status_code == 200
    assert "18:00-22:00" in before.json()["answer"]

    # Edit KB on disk: update A1 hours and reduce maxPartySize from 6 to 5
    updated_docs = json.loads(kb_file.read_text(encoding="utf-8"))
    for doc in updated_docs:
        if doc["id"] == "KB-A1":
            doc["content"] = doc["content"].replace("18:00-22:00", "18:30-22:30")
            doc["content"] = doc["content"].replace("parties of 1-6", "parties of 1-5")
            doc["policy"]["dinnerOpen"] = "18:30"
            doc["policy"]["dinnerClose"] = "22:30"
            doc["policy"]["maxPartySize"] = 5
    kb_file.write_text(json.dumps(updated_docs, indent=2), encoding="utf-8")

    reloaded = client.post("/knowledge/reload", headers=headers_a)
    assert reloaded.status_code == 200
    body = reloaded.json()
    assert body["status"] == "reloaded"
    assert body["tenantId"] == "A"
    assert body["documentIds"] == ["KB-A1", "KB-A2"]
    assert "KB-B1" not in body["documentIds"]

    after = client.post(
        "/chat",
        headers=headers_a,
        json={"sessionId": "kb-reload", "venueId": "A1", "message": "What are the dinner hours?"},
    )
    assert after.status_code == 200
    assert "18:30-22:30" in after.json()["answer"]

    # Updated maxPartySize=5 is also active immediately for party of 6
    party6 = client.post(
        "/chat",
        headers=headers_a,
        json={
            "sessionId": "kb-party6",
            "venueId": "A1",
            "message": "Book Harbor North on 2026-11-27 at 19:00 for 6, name Alice",
        },
    )
    assert party6.status_code == 200
    assert party6.json()["actionStatus"] == "handoff_required"
    assert party6.json()["handoffReason"] == "party_size_exceeds_limit"

    # Broken JSON returns 422 and preserves previously loaded valid KB in memory
    kb_file.write_text("{broken json", encoding="utf-8")
    failed = client.post("/knowledge/reload", headers=headers_a)
    assert failed.status_code == 422
    assert str(tmp_path) not in failed.text

    still_valid = client.post(
        "/chat",
        headers=headers_a,
        json={"sessionId": "kb-reload", "venueId": "A1", "message": "What are the dinner hours?"},
    )
    assert still_valid.status_code == 200
    assert "18:30-22:30" in still_valid.json()["answer"]
