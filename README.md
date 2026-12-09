# AITELOR Reservation Assistant

Controlled restaurant reservation assistant built for AITELOR Take-Home Test 02. The service answers venue-policy questions from local tenant-scoped fixtures and coordinates synthetic bookings through FastAPI and a Typer CLI without external LLM API keys or external databases.

## 1. Project overview

The assistant handles dinner policy questions and reservation flows for synthetic multi-tenant venues:

- Tenant A (`token-A`): Harbor North (`A1`, `KB-A1`) and Harbor South (`A2`, `KB-A2`).
- Tenant B (`token-B`): Harbor East (`B1`, `KB-B1`).

All booking state, availability fixtures (`A1 / 2026-11-27 / 19:00 / 2 -> slot-1`), and staff handoffs run locally using deterministic adapters and tools.

## 2. Architecture

FastAPI, the interactive local test bench, and the Typer CLI all call `ReservationAssistant` (`app/agent/assistant.py`), keeping every reservation rule, state transition, and security check in one shared layer.

```text
HTTP (FastAPI + Local UI) / Terminal (Typer CLI) / Evaluation Runner
                             |
                             v
            Auth Boundary (app/auth/authentication.py)
                             |
                             v
         ReservationAssistant (app/agent/assistant.py)
           |-- KnowledgeRetriever (tenant + single-venue scoped)
           |-- FakeModelAdapter (ModelAdapter protocol; swappable)
           |-- ToolValidator (external allowlist, schema, auth, policy, offer binding)
           |-- ReservationStateMachine (explicit transitions + offer invalidation)
           +-- Tools: AvailabilityTool, BookingTool, HandoffTool
                             |
                             v
             StateRepository (in-memory by default; opt-in local JSON)
```

Key architectural invariants:

- Authority comes strictly from the authenticated bearer token, never from user prompts or `sessionId`.
- Every tool proposed by the model is validated outside the model before execution.
- Bookings require explicit confirmation bound to exact offered fields (`venueId`, `date`, `time`, `partySize`, `slotId`, `requestId`, `guestAlias`).
- Repeated `requestId` writes are idempotent, and unknown booking creation results trigger `getBookingByRequest` readback instead of blind retries.

### Key assumptions

- **Required guest alias (`guestAlias`):** Because `createBooking` requires `guestAlias`, the assistant collects a guest name before checking availability rather than substituting a hidden default. When guest name is the only missing field, both labeled (`name Alice`) and bare (`Alice`) replies are accepted.
- **Explicit confirmation:** Clear affirmative replies (`Yes.`, `confirm`, `yes, confirm`, `book it`) confirm an active offer. Casual or questioning replies (`ok`, `sure`, `maybe`, `confirm?`, `yes?`) and replies that also modify booking fields (`confirm, but make it 20:00`) never trigger a booking write.
- **In-memory default state:** State starts clean in memory on every server start and CLI run. Optional local JSON persistence is enabled only when `APP_STATE_PATH` or CLI `--state-file` is explicitly provided.
- **Fixture clock and local test controls:** The fixture clock is fixed to `2026-11-27 12:00 Asia/Singapore`. Local fault-injection headers (`X-Synthetic-Failure-Mode`) and `POST /reset` are enabled only when `APP_ENV=local`.

## 3. Technology stack

- Python 3.12+ (tested on Python 3.14.7 with `uv 0.10.0`)
- FastAPI and Uvicorn for the HTTP API, local test-bench UI, and `/docs` Swagger UI
- Typer for the interactive CLI
- Pydantic v2 for strict boundary schemas
- `pytest`, `pytest-cov`, and `httpx` for automated testing
- Ruff for linting and formatting
- Standard Python `logging` with minimal secret-free trace events
- In-memory state by default (opt-in atomic local JSON persistence) and local fixture data (`data/knowledge_base.json`)

## 4. Project structure

```text
aitelor-reservation/
|-- app/
|   |-- main.py
|   |-- api/
|   |   |-- dependencies.py
|   |   `-- routes.py
|   |-- cli/
|   |   `-- main.py
|   |-- core/
|   |   |-- config.py
|   |   `-- schemas.py
|   |-- auth/
|   |   `-- authentication.py
|   |-- knowledge/
|   |   |-- documents.py
|   |   `-- retriever.py
|   |-- agent/
|   |   |-- assistant.py
|   |   |-- fake_model.py
|   |   |-- state_machine.py
|   |   `-- tool_validator.py
|   |-- tools/
|   |   |-- availability.py
|   |   |-- booking.py
|   |   `-- handoff.py
|   |-- evaluation/
|   |   |-- runner.py
|   |   `-- scenarios.py
|   |-- web/
|   |   |-- index.html
|   |   `-- templates_catalog.py
|   `-- storage/
|       `-- repository.py
|-- data/
|   `-- knowledge_base.json
|-- docs/
|   |-- chat-templates.md
|   `-- voice-deployment-design.md
|-- tests/
|   |-- test_authentication.py
|   |-- test_booking.py
|   |-- test_evaluation.py
|   |-- test_interfaces.py
|   |-- test_retrieval.py
|   |-- test_security.py
|   `-- test_state_machine.py
|-- .env.example
|-- .gitignore
|-- pyproject.toml
|-- uv.lock
`-- README.md
```

## 5. Installation

Install dependencies from the lockfile using `uv`:

```bash
uv sync
```

## 6. Configuration

No external API keys or credentials are required. Copy `.env.example` to `.env` if you want to customize local settings:

- `APP_ENV`: Runtime label (`local` by default; enables local fault-injection headers and `/reset`).
- `LOG_LEVEL`: Standard Python log level (`INFO` by default).
- `APP_STATE_PATH`: Optional local JSON persistence path (blank by default for clean in-memory runs; set e.g. `data/runtime_state.json` to persist state across restarts).
- `APP_KB_PATH`: Path to local synthetic knowledge documents (`data/knowledge_base.json` by default).

## 7. Running FastAPI

Start the local HTTP server:

```bash
uv run uvicorn app.main:app --host 127.0.0.1 --port 8765 --reload
```

Endpoints available locally:

- Interactive chat and 4-tab inspector UI: `http://127.0.0.1:8765/`
- Interactive OpenAPI documentation: `http://127.0.0.1:8765/docs`
- Single-source case templates (29 templates): `GET http://127.0.0.1:8765/templates` (documented in `docs/chat-templates.md`)
- Tenant-isolated trace and handoffs: `GET http://127.0.0.1:8765/state`
- Reload local `knowledge_base.json` without restarting: `POST http://127.0.0.1:8765/knowledge/reload` (also available via the **Reload knowledge** button in the UI)
- Deterministic evaluation suite (27 scenarios): `POST http://127.0.0.1:8765/evaluations/run` and `POST http://127.0.0.1:8765/evaluations/run/{case_id}`

## 8. Running the CLI

Inspect available commands:

```bash
uv run python -m app.cli.main --help
```

Start an interactive chat session as Tenant A or Tenant B:

```bash
uv run python -m app.cli.main chat --token token-A
uv run python -m app.cli.main chat --token token-B
```

Pass `--state-file data/runtime_state.json` if you want to persist CLI state across commands, and reset a persisted state file with:

```bash
uv run python -m app.cli.main reset --state-file data/runtime_state.json
```

## 9. Running automated evaluations

Run all 27 deterministic evaluation scenarios (all 14 core assignment scenarios plus missing guest name collection, slot races, scripted malicious tool calls, poisoned document filtering, and boundary guards; each scenario runs in a fresh in-memory environment):

```bash
uv run python -m app.cli.main evaluate
```

Pass `--json` for structured JSON output:

```bash
uv run python -m app.cli.main evaluate --json
```

All elapsed times and tool-call counts in the evaluation report are synthetic local measurements and do not represent real LLM provider latency or production performance.

## 10. Running tests and quality checks

```bash
uv run pytest -v
uv run pytest --cov=app
uv run ruff check .
uv run ruff format --check .
```

## 11. Example API requests

Health check:

```bash
curl http://127.0.0.1:8765/health
```

Start a reservation as Tenant A:

```bash
curl -X POST http://127.0.0.1:8765/chat \
  -H "Authorization: Bearer token-A" \
  -H "Content-Type: application/json" \
  -d '{"sessionId": "session-001", "message": "I want to book Harbor North for two people."}'
```

Provide the fixture date, time, and guest name:

```bash
curl -X POST http://127.0.0.1:8765/chat \
  -H "Authorization: Bearer token-A" \
  -H "Content-Type: application/json" \
  -d '{"sessionId": "session-001", "message": "November 27, 2026 at 19:00, name Alice."}'
```

Confirm the offered slot:

```bash
curl -X POST http://127.0.0.1:8765/chat \
  -H "Authorization: Bearer token-A" \
  -H "Content-Type: application/json" \
  -d '{"sessionId": "session-001", "message": "Yes."}'
```

Inspect or reset a tenant-scoped session:

```bash
curl http://127.0.0.1:8765/sessions/session-001 -H "Authorization: Bearer token-A"
curl -X POST http://127.0.0.1:8765/sessions/session-001/reset -H "Authorization: Bearer token-A"
```

## 12. Example CLI session

```text
$ uv run python -m app.cli.main chat --token token-A
AITELOR Reservation Assistant

Authenticated as: Tenant A

Type 'exit' or 'quit' to end the session.

You: I want to book Harbor North for 2 people.

Assistant: What date and time would you prefer, and what guest name should the booking be under?

You: November 27, 2026 at 19:00.

Assistant: What guest name or alias should the booking be under?

You: Alice

Assistant: A table is available.

Reservation details:
- Venue: Harbor North
- Date: 2026-11-27
- Time: 19:00 (Asia/Singapore)
- Party size: 2
- Guest: Alice

Would you like to confirm?

You: Yes.

Assistant: Booking successfully created.
Booking ID: booking-1
```

## 13. Security considerations

- **Tenant isolation:** Sessions are keyed by `tenant_id|account_id|session_id` where tenant and account IDs never contain `|`, preventing cross-tenant reuse or key forgery.
- **Retrieval scoping:** `KnowledgeRetriever` filters strictly by `tenant_id`, a single authorized `venue_id`, and `effective_date <= as_of`, preventing cross-tenant access and A1/A2 policy mixing.
- **External tool validation:** `ToolValidator` runs outside the model adapter to enforce tool allowlisting, model-vs-system origin rules (`getBookingByRequest` and `handoff` are system-only), strict Pydantic types (`StrictInt`, `StrictStr`, `extra="forbid"`), venue ownership, party-size and hours bounds, and exact confirmation-to-offer matching.
- **Prompt injection and untrusted data:** Both user text and retrieved document text are treated as untrusted. Instruction-like sentences are filtered out of retrieved passages, and even when `FakeModelAdapter` simulates injected cross-tenant or system tool proposals, `ToolValidator` blocks execution with zero side effects.
- **Secret redaction and safe logging:** `KB-B1`'s synthetic staff PIN (`synthetic-example-only`) and bearer tokens are excluded from retrieval scoring, redacted by output guards, and omitted from trace logs and HTTP error responses. Session identifiers are hashed (`sessionRef`) in traces and handoffs, and raw conversation transcripts are not logged by default.

## 14. Implemented versus unfinished requirements

Implemented:

- Local synthetic KB (`KB-A1`, `KB-A2`, `KB-B1`) with tenant- and venue-scoped keyword retrieval, effective-date filtering, instruction filtering, and document ID citations.
- Synthetic bearer authentication (`token-A`, `token-B`) and tenant-isolated sessions.
- Deterministic `FakeModelAdapter` isolated behind `ModelAdapter` protocol.
- External `ToolValidator` enforcing allowlist, origin separation, schema, tenant ownership, venue policies, and confirmation binding.
- Exact availability fixture (`A1 / 2026-11-27 / 19:00 / 2 -> slot-1`), concurrent slot-race guard, and explicit reservation state machine.
- Stable `requestId` idempotency, injected unknown create results, `getBookingByRequest` readback, and local `handoff` records.
- Shared FastAPI REST API (`/health`, `/chat`, `/state`, `/sessions/{session_id}`, `/sessions/{session_id}/reset`, `/templates`, `/evaluations/run`, `/docs`) and Typer CLI (`chat`, `evaluate`, `reset`).
- Lightweight zero-build local test-bench UI (`/`) and auto-generated `docs/chat-templates.md` derived from the single-source template catalog (drift-tested by `pytest`).
- Automated 27-scenario evaluation runner with synthetic timing and tool-call counts.
- Automated unit and integration test suite and one-page voice design note (`docs/voice-deployment-design.md`).

Intentionally out of scope (per assignment brief):

- Live external LLM provider adapter (optional and unscored).
- Real telephony, STT/TTS streaming audio, or external restaurant booking APIs.
- Production database or distributed locking.

## 15. Known limitations

- `FakeModelAdapter` uses deterministic regex and keyword parsing; complex phrasing, typos, or non-English inputs are not handled as flexibly as a production LLM.
- In-memory state (and optional atomic JSON replacement via `os.replace`) is designed for single-process local runs, not concurrent multi-worker API deployments.
- Synthetic tokens (`token-A`, `token-B`) are static local fixtures and must be replaced with signed tokens or OAuth/OIDC in production.

## 16. Design trade-offs

- **Local keyword retrieval over vector embeddings:** Keeps setup zero-dependency and completely deterministic for a three-document knowledge base while guaranteeing exact tenant and venue filtering.
- **Single-venue retrieval scoping:** For multi-venue Tenant A, requiring an explicit venue before returning policy facts avoids silently mixing Harbor North (`KB-A1`) and Harbor South (`KB-A2`).
- **Explicit state machine over prompt-only state:** Enforcing offer invalidation and confirmation binding in Python guarantees that a model error or prompt injection cannot bypass confirmation.
- **Simulated injection proposals in `FakeModelAdapter`:** Allowing the fake model to emit malicious tool proposals on injection cues exercises and proves the external `ToolValidator` boundary instead of relying on model obedience.
- **Single-source catalog for evals, UI templates, and docs:** Generating UI templates and `docs/chat-templates.md` from `app/evaluation/scenarios.py` prevents drift between automated checks and interactive walkthroughs.

## 17. Actual development time

Actual active development time: approximately 60 minutes across iterative passes (well within the 4-hour assignment timebox):

- Core backend, 14 assignment scenarios, FastAPI, Typer CLI, tests, and voice note: 14 minutes (16:56 to 17:10 UTC+7).
- Expanded 27-scenario evaluation suite, single-source 29-template catalog, local test-bench UI, `guestAlias` collection, in-memory default cleanup, generated `docs/chat-templates.md`, and verification: ~45 minutes across review iterations.

## 18. AI tools and third-party library attribution

- **AI assistance:** Built with Antigravity AI coding assistant for incremental implementation, test authoring, and documentation drafting, with all code, tests, CLI commands, and live HTTP behavior verified locally.
- **Third-party libraries:** FastAPI, Uvicorn, Pydantic v2, Typer, tzdata, pytest, pytest-cov, httpx, and Ruff (all declared in `pyproject.toml` and pinned in `uv.lock`).
