# CareRelay — Multilingual Voice AI Receptionist & Emergency Triage Agent

**Production-oriented Twilio ConversationRelay voice agent featuring sub-millisecond multilingual emergency red-flag triage (`en-US` / `vi-VN` / `es-MX`), atomic double-booking-proof SQLite scheduling, true async barge-in cancellation, and a real-time Live Operator Mission Control Dashboard — built for the Twilio Voice AI Challenge (Track 1: The Voice AI Agent / Phone Hotline).**

[![License: MIT](https://img.shields.io/badge/License-MIT-10b981.svg)](./LICENSE)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-38bdf8.svg)](./pyproject.toml)
[![Twilio ConversationRelay](https://img.shields.io/badge/Protocol-Twilio%20ConversationRelay-ef4444.svg)](./app/session.py)
[![Pytest 22/22](https://img.shields.io/badge/Tests-22%2F22%20PASS-22c55e.svg)](./tests)
[![Docker Ready](https://img.shields.io/badge/Deploy-Docker%20Ready-14b8a6.svg)](./Dockerfile)

**[GitHub Repository](https://github.com/NGrey9/carerelay-twilio)** · **[Devpost Submission Guide](./DEVPOST_SUBMISSION.md)** · **[VeriStack Studio](https://ngrey9.github.io/veristack-studio/)**

> **Clinical Safety & Local Simulator Notice:** CareRelay is a voice triage and scheduling assistant prototype for demonstration and software engineering workflows — it is **not** a medical device or a substitute for 911 / emergency medical services; red-flag detections explicitly instruct callers in immediate danger to call 911 and escalate to a human triage nurse. With zero API keys configured, CareRelay automatically runs in **Local Simulator & Deterministic Replay Mode** (seeding demo clinic slots/orders into SQLite and logging simulated SMS/outbound calls) so judges can test the exact `/ws/conversation` wire protocol in one click before wiring live Twilio or LLM credentials.

---

## Core Capabilities

| Area | Implementation in CareRelay |
| :--- | :--- |
| **Twilio ConversationRelay TwiML** | `POST /voice/inbound` validates `X-Twilio-Signature` (HMAC-SHA1, reverse-proxy aware) and returns `<Response><Connect action=".../voice/handoff"><ConversationRelay url="wss://.../ws/conversation" interruptible="any" dtmfDetection="true" .../></Connect></Response>`. |
| **Full WebSocket Wire Protocol** | Handles every incoming event (`setup`, `prompt`, `interrupt`, `dtmf`, `error`) and emits every outgoing control frame (`text` token streaming, `language`, `sendDigits`, `end` with PCI-scrubbed JSON `handoffData`). |
| **True Async Barge-In (`interrupt`)** | Streams assistant responses inside a cancellable `asyncio.Task`. When a caller speaks over the agent, CareRelay immediately cancels streaming and truncates committed memory to the exact `utteranceUntilInterrupt` prefix the caller heard. |
| **Dual-Brain `<1ms` Emergency Reflex** | Deterministic clinical red-flag detector (`app/triage.py`) screens English, Vietnamese, and Spanish utterances *before* any LLM call for chest pain, respiratory distress, stroke signs, severe bleeding, or anaphylaxis — scrubs PCI/SSN patterns, logs a P1 ticket, and escalates via `<Connect action="/voice/handoff">`. |
| **Conflict-Free Atomic SQLite Tools** | Books, reschedules, and cancels appointments inside `BEGIN IMMEDIATE` transactions backed by a partial `UNIQUE(provider, slot_start) WHERE status = 'booked'` index — making concurrent double-booking impossible — and dispatches SMS confirmations. |
| **Multi-LLM + Zero-Key Fallback** | Supports **OpenAI** (`OPENAI_API_KEY`), **Google Gemini** (`GEMINI_API_KEY`), and a zero-key `<5ms` **Deterministic Local Engine** (`LLM_PROVIDER=auto` selects configured APIs and automatically falls back locally if an upstream LLM fails mid-call). |
| **Live Operator Dashboard & Call Simulator** | Real-time `/ws/dashboard` telemetry console showing active calls, transcripts, per-turn latency (ms), tool calls, SQLite schedule state, emergency banners, Raw Wire Protocol inspector, 4 one-click demo scenarios, DTMF keypad, Web Speech API mic/TTS, and a judge **Outbound Call Trigger** (`POST /api/calls/outbound`). |

---

## 1-Command Quickstart (Zero API Keys Required)

Requires **Python `>= 3.11`** (verified on Python `3.13.9`).

```bash
pip install -r requirements.txt && uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Open **`http://127.0.0.1:8000`** in your browser:
1. Click any of the **4 One-Click Guided Demo Scenarios** (*Book + Interrupt + Reschedule*, *Chest Pain Emergency Handoff*, *Rx Lookup + Pharmacy `sendDigits`*, *Live Switch EN → Tiếng Việt*).
2. Or click **`▶ Start Call (setup)`**, speak/type turns, press the **DTMF keypad (`1`, `2`, `3`, `9`, `0`, `#`)**, and hit **`⚡ Barge-In (interrupt)`** mid-stream while inspecting live JSON frames in **ConversationRelay Raw Wire Protocol**.

### Automated Test Suite (`22/22 PASS`)

```bash
pytest -v
```

### Run via Docker

```bash
docker build -t carerelay-twilio .
docker run -p 8000:8000 --env-file .env carerelay-twilio
```

---

## Architecture

```mermaid
flowchart LR
    Caller["PSTN Caller / Browser Call Simulator"] -->|"POST /voice/inbound"| TwiML["FastAPI TwiML & X-Twilio-Signature"]
    TwiML -->|"Connect + ConversationRelay"| WS["WS /ws/conversation"]
    WS -->|"setup, prompt, interrupt, dtmf, error"| Session["ConversationRelaySession (Async Barge-In)"]
    Session -->|"<1ms Safety Reflex"| Triage["Emergency Triage & PCI Redactor"]
    Session -->|"Tool-Calling Loop"| LLM["LLM Adapter: Local / OpenAI / Gemini"]
    LLM --> Tools["Safe Tool Executor"]
    Tools -->|"BEGIN IMMEDIATE + UNIQUE Slot Lock"| DB[("SQLite: calls, appointments, orders, escalations, sms")]
    Session -->|"text, language, sendDigits, end"| Caller
    WS -->|"POST /voice/handoff + HandoffData"| Handoff["TwiML Dial / Escalation Desk"]
    Session -->|"Live Telemetry Events"| Hub["WS /ws/dashboard"]
    Hub --> UI["Live Operator Dashboard & Wire Inspector"]
```

### Repository Structure

```text
carerelay-twilio/
├── .github/workflows/ci.yml    # GitHub Actions CI (Python 3.11 & 3.13 pytest suite)
├── app/
│   ├── config.py               # Environment settings (Pydantic Settings)
│   ├── security.py             # HMAC-SHA1 X-Twilio-Signature validation (HTTP + WS + proxy headers)
│   ├── database.py             # SQLite schema, auto-seeded clinic slots/orders, UNIQUE booking lock
│   ├── models.py               # Twilio ConversationRelay Pydantic schemas
│   ├── triage.py               # <1ms EN/VI/ES red-flag triage, language detection & PCI redaction
│   ├── tools.py                # Safe booking, rescheduling, order lookup, language & escalation tools
│   ├── llm_adapters.py         # Dual-Brain Orchestrator (Local Deterministic + OpenAI + Gemini)
│   ├── session.py              # WebSocket session controller & cancellable streaming barge-in
│   ├── twilio_client.py        # Twilio REST client (Outbound Call & SMS) with local simulator mode
│   ├── telemetry.py            # Real-time WebSocket hub for /ws/dashboard
│   └── main.py                 # FastAPI routes, TwiML builders & static dashboard server
├── static/                     # Dark-mode Mission Control UI & Browser Call Simulator
├── tests/                      # 22 unit, concurrency, security, LLM adapter & WebSocket tests
├── .env.example                # Complete environment template (zero hardcoded secrets)
├── DEVPOST_SUBMISSION.md       # Devpost entry copy, 3-minute video script & Twilio wiring guide
├── Dockerfile                  # Production-ready Python 3.13 slim container
├── LICENSE                     # MIT License (Copyright 2026 Nguyen Thanh Nhan)
├── pyproject.toml              # Package metadata & pytest configuration
└── requirements.txt            # Minimal runtime & test dependencies
```

---

## Connecting Live Twilio Voice & Commercial LLMs

1. Copy `.env.example` to `.env` (never commit `.env` or real keys):
   - Set `PUBLIC_BASE_URL=https://<your-public-domain>` (ngrok, Fly.io, Render, or Cloud Run).
   - Set `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`, `TWILIO_PHONE_NUMBER`, `ESCALATION_HUMAN_NUMBER`, and enable `TWILIO_VALIDATE_SIGNATURE=true`.
   - Optionally set `OPENAI_API_KEY` or `GEMINI_API_KEY` (`LLM_PROVIDER="auto"` auto-detects configured providers and keeps the local deterministic engine as a mid-call fallback).
2. In **Twilio Console → Phone Numbers → Manage → Active Numbers**, configure **A call comes in** as `Webhook` (`HTTP POST`) pointing to `https://<your-public-domain>/voice/inbound`.
3. Call your Twilio number directly or click **`📞 Trigger Outbound Call`** in the Dashboard. Full step-by-step setup instructions are documented in [DEVPOST_SUBMISSION.md](./DEVPOST_SUBMISSION.md).

---

## Security Controls

- **Exact `X-Twilio-Signature` Verification:** Implements Twilio's HMAC-SHA1 request signature validation for both HTTP webhooks (`/voice/inbound`, `/voice/handoff`) and WebSocket handshakes (`/ws/conversation`), supporting `X-Forwarded-Proto` / `X-Forwarded-Host` behind reverse proxies and verified byte-for-byte against Twilio's official test vector (`RSOYDt4T1cUTdK1PDd93/VVr8B8=`). Rejects invalid signatures with HTTP `403` and WebSocket close code `1008`.
- **PCI & Sensitive Data Redaction:** Scrubs credit card numbers, SSN-like sequences, and CVV patterns before writing transcripts, escalation tickets, or `handoffData` JSON payloads.
- **Transactional Integrity:** Atomic SQLite `BEGIN IMMEDIATE` + partial `UNIQUE` constraints prevent concurrent double-booking race conditions (verified via an 8-thread concurrent stress test in `tests/test_database_tools.py`).
- **XML Attribute Escaping:** All dynamic TwiML values are safely escaped via `xml.sax.saxutils.escape`.

---

## Transparency: Simulator Mode & AI-Assisted Engineering

- **Local Simulator & Deterministic Replay Mode:** Running without external credentials launches the full Twilio ConversationRelay WebSocket state machine locally with auto-seeded clinic slots/prescriptions and simulated SMS/outbound call logging (clearly badged `ENGINE: LOCAL` and `TWILIO: SIMULATOR` in the UI header).
- **Human Accountability & AI-Assisted Workflow:** CareRelay is designed, engineered, and maintained by **Nguyen Thanh Nhan (`NGrey9`, VeriStack Studio)**. AI coding assistants were used to accelerate boilerplate, test-case coverage, and documentation drafting, while every protocol transition, Twilio HMAC test vector, PCI redaction rule, and concurrency invariant is verified deterministically by the `22/22` automated `pytest` suite.

---

## Maintainer & License

- **Author:** Nguyen Thanh Nhan (`NGrey9`) — [VeriStack Studio](https://ngrey9.github.io/veristack-studio/)
- **Email:** [nguyennhanqng123@gmail.com](mailto:nguyennhanqng123@gmail.com)
- **Repository:** [https://github.com/NGrey9/carerelay-twilio](https://github.com/NGrey9/carerelay-twilio)
- **License:** [MIT License](./LICENSE) — Copyright © 2026 Nguyen Thanh Nhan (NGrey9 / VeriStack Studio)
