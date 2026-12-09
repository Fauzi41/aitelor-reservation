# Voice and deployment design note

This note explains how the reservation service extends to a real-time phone channel without weakening tenant isolation, confirmation binding, or booking idempotency.

## STT and TTS placement

The reservation service stays transport-agnostic. A voice gateway handles SIP or WebRTC media and converts audio at the edge of `ReservationAssistant.handle_message`.

- **STT ingress:** Voice Activity Detection (VAD) segments caller audio and streams frames to streaming Speech-to-Text. Partial transcripts drive endpointing, while only finalized utterances enter the assistant. `AuthContext` (`tenant_id` and `allowed_venues`) comes from the called restaurant DID or signed trunk metadata, never from spoken words.
- **Core service:** Tenant-scoped retrieval, model proposals, external `ToolValidator`, explicit state machine, and idempotent booking tools remain unchanged.
- **TTS egress:** `AssistantResponse.answer` streams sentence-by-sentence into low-latency Text-to-Speech. Concise confirmation readbacks ("Harbor North, 27 November at 19:00 for two. Say yes to confirm.") keep spoken turns verifiable.

## Interruption handling and human takeover

During TTS playback, the gateway monitors VAD and cancels outbound audio within 150 ms when caller speech starts (barge-in).

- During policy playback or field collection, discard unsent audio and process the new utterance as the next turn.
- During `AWAITING_CONFIRMATION`, never trigger `createBooking` from a partial transcript. If the caller changes venue, date, time, or party size mid-sentence, invalidate `pending_offer` and require a new offer and confirmation.
- During `CREATING_BOOKING`, let the in-flight write complete or time out, then reconcile via `getBookingByRequest` using the same `requestId`.
- **Human takeover:** When state reaches `HANDOFF` (party above venue limit, unknown readback, or caller request), the gateway warm-transfers the call to staff (SIP REFER) with the local `HandoffRecord` (`handoffId`, `reason`, redacted `summary`, and `requestId`) and detaches the AI session so no late tool call can fire.

## Latency budgets and cost measurement

Phone conversations feel natural when end-of-speech to first audio stays under 1,000 ms (p50) and 1,600 ms (p95).

| Stage | Target p50 | Target p95 |
| --- | --- | --- |
| Endpointing and final STT | 250 ms | 400 ms |
| Retrieval, LLM decision, and tool validation | 350 ms | 650 ms |
| Availability or booking API call | 150 ms | 300 ms |
| TTS time-to-first-audio and media jitter | 200 ms | 250 ms |
| **Total turn latency** | **950 ms** | **1,600 ms** |

Measure unit cost per completed booking and per call minute, tagged by `tenant_id` without logging secrets or raw audio: telephony connected minutes, billed STT audio seconds, LLM input and output tokens per turn, TTS characters synthesized, and waste rate from handoffs or abandoned confirmations.

## Limits of fake-model evaluation

The `FakeModelAdapter` suite verifies control-plane invariants (tenant isolation, external validation, confirmation binding, idempotency, and unknown-outcome readback). It cannot establish:

- **Real LLM behavior:** Hallucination rate on paraphrased policies, subtle prompt injection resistance, structured tool-call accuracy, or provider latency variance.
- **Multilingual performance:** Code-switching (such as English, Mandarin, and Singlish in Singapore), accent word-error rate, locale date parsing, or non-English TTS naturalness.
- **Voice quality:** Restaurant background noise, overlapping speech, barge-in false triggers, acoustic echo, ASR homophones ("four" vs "for", "19:00" vs "9:00"), and spoken prosody.
