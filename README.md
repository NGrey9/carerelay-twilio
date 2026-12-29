# CareRelay — Multilingual Voice AI Receptionist & Emergency Triage Agent

**Production-oriented Twilio ConversationRelay voice agent featuring sub-millisecond multilingual clinical emergency triage (`en-US` / `es-MX` / `vi-VN`), Luhn-aware PCI/PHI zero-leak redaction, SQLite WAL atomic double-booking-proof scheduling, true async mid-sentence barge-in cancellation, and a Strict-CSP Live Operator Mission Control Dashboard + Browser Call Simulator — built for the Twilio Voice AI Challenge (Track 1: The Voice AI Agent / Phone Hotline).**

[![License: MIT](https://img.shields.io/badge/License-MIT-10b981.svg)](./LICENSE)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-38bdf8.svg)](./pyproject.toml)
[![Twilio ConversationRelay](https://img.shields.io/badge/Protocol-Twilio%20ConversationRelay-ef4444.svg)](./app/session.py)
[![Pytest 39/39](https://img.shields.io/badge/Tests-39%2F39%20PASS-22c55e.svg)](./tests)
[![Security: Strict CSP](https://img.shields.io/badge/UI-Strict%20CSP%20%C2%B7%200%20innerHTML-a855f7.svg)](./tests/test_pro_hardening.py)
[![Docker Ready](https://img.shields.io/badge/Deploy-Docker%20Ready-14b8a6.svg)](./Dockerfile)

**[GitHub Repository](https://github.com/NGrey9/carerelay-twilio)** · **[Devpost Submission Guide](./DEVPOST_SUBMISSION.md)** · **[VeriStack Studio](https://ngrey9.github.io/veristack-studio/)**

> **Clinical Safety & Local Simulator Notice:** CareRelay is a voice triage and scheduling assistant prototype for demonstration and software engineering workflows — it is **not** a medical device or a substitute for 911 / emergency medical services; clinical red-flag detections explicitly instruct callers in immediate danger to call 911 and escalate to a human triage nurse with `EMERGENCY_ESCALATED`. With zero API keys or paid Twilio account configured, CareRelay runs 100% locally in **Local Simulator & Deterministic Replay Mode** (seeding demo clinic slots/orders into SQLite WAL and logging simulated SMS/outbound calls) so judges can test the exact `/ws/conversation` Twilio ConversationRelay wire protocol in one click right inside the browser.

---

## Upgraded Judge-Ready Capabilities

| Capability | Implementation & Verification in CareRelay |
| :--- | :--- |
| **1. Multilingual Appointment Booking (`EN` / `ES` / `VI`)** | Dynamic mid-call language switching emitting exact ConversationRelay `{"type":"language","ttsLanguage":...,"transcriptionLanguage":...}` frames (`en-US`, `es-MX`, `vi-VN`), plus an interactive **SQLite WAL Multilingual Slot Picker** to book real doctor/time slots via Voice WebSocket with instant SMS confirmation. |
| **2. Live Mid-Sentence Barge-In (`interrupt`)** | Streams spoken responses inside a cancellable `asyncio.Task`. When a caller interrupts mid-sentence, CareRelay cancels remaining TTS frames immediately, logs `chunks_sent` vs `chunks_cancelled`, truncates assistant memory strictly to `utteranceUntilInterrupt`, and pivots cleanly with zero echo. |
| **3. PCI / PHI Zero-Leak Redaction Stress Test** | Scrubs **Luhn-validated payment card PANs**, CVVs, SSNs, passwords/PINs, and explicit PHI (DOB / MRN) **before** writing to SQLite, dashboard broadcasts, or LLM context. Includes a side-by-side **Raw Blocked vs. Persisted SQLite DB Proof Card** verified directly via `GET /api/calls/{callSid}`. |
| **4. Clinical Red-Flag Emergency Escalation** | Deterministic `<1ms` Safety Reflex (`app/triage.py`) screens English, Spanish, and Vietnamese utterances for cardiac/respiratory/neurological red flags (`chest pain`, `trouble breathing`, `đau ngực`, `dolor de pecho`) *before* any LLM call — sets `EMERGENCY_ESCALATED`, **blocks LLM routine booking (`0` appointments created)**, flashes a pulsing dashboard alert, and emits `end` with structured `handoffData`. |
| **Live ConversationRelay Wire Frame Inspector** | Dedicated full-width bidirectional protocol inspector displaying exact `setup`, `prompt`, `interrupt`, `text`, `language`, `dtmf`, `sendDigits`, and `end` JSON frames with type filter pills, live counters, and 1-click JSON trace copy. |
| **Twilio Voice TwiML & `X-Twilio-Signature`** | `POST /voice/inbound`, `POST /voice/handoff`, and `WS /ws/conversation` validate Twilio's HMAC-SHA1 `X-Twilio-Signature` (reverse-proxy aware, verified byte-for-byte against Twilio's official test vector `RSOYDt4T1cUTdK1PDd93/VVr8B8=`) with full XML attribute & body escaping. |
| **SQLite WAL 8-Thread Atomic Slot Lock** | `BEGIN IMMEDIATE` transactions backed by SQLite `WAL` mode and a partial `UNIQUE(provider, slot_start) WHERE status = 'booked'` index guarantee **0 double-bookings** under 8-thread concurrent contention. |
| **Strict-CSP Zero-CDN Zero-`innerHTML` UI** | Enforces `Content-Security-Policy: default-src 'self'; script-src 'self'; style-src 'self'; object-src 'none'; frame-ancestors 'none'`, `CORS allow_credentials=False`, `0` external CDNs, `0` `innerHTML`/`outerHTML`/`insertAdjacentHTML`, and `0` inline `on*`/`style=` attributes. |
| **Multi-LLM + Zero-Key Circuit Breaker** | Supports **OpenAI** (`OPENAI_API_KEY`), **Google Gemini** (`GEMINI_API_KEY`), and a zero-key `<5ms` **Deterministic Local Engine** (`LLM_PROVIDER=auto` selects configured commercial LLMs and falls back locally on upstream outages while never delaying emergency triage). |

---

## 1-Command Quickstart (100% Local — Zero Paid Twilio or LLM Keys Required)

Requires **Python `>= 3.11`** (verified on Python `3.13.9`).

```bash
pip install -r requirements.txt && uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Open **`http://127.0.0.1:8000`** in your browser:
1. Click the **4 One-Click Clinical Judge Scenarios**:
   - **1. Multilingual Booking (`EN` / `ES` / `VI`)** — watch live `language` wire frames and real SQLite WAL slot locking.
   - **2. Mid-Sentence Barge-In / Interrupt** — watch live mid-stream `interrupt` cut TTS immediately and pivot to `RX-4091`.
   - **3. PCI / PHI Zero-Leak Redaction** — compare blocked raw caller secrets against the verified clean SQLite DB transcript (`0` raw secrets persisted).
   - **4. Red-Flag Emergency Escalation** — watch `<1ms` triage trigger `EMERGENCY_ESCALATED`, block routine LLM booking (`0` booked), and emit `end.handoffData`.
2. Pick any open doctor/slot + language (`en-US`, `es-MX`, `vi-VN`) in the **Live SQLite WAL Multilingual Slot Picker** or start a custom call with DTMF keypad (`1`, `2`, `3`, `9`, `0`, `#`), Web Speech API mic/TTS, and the **Live ConversationRelay WebSocket Wire Frame Inspector**.

### Automated Test Suite (`39/39 PASS`)

```bash
pytest -v
```

Covers Twilio official HMAC-SHA1 vector, reverse-proxy signature enforcement, XML injection escaping, Strict CSP & `CORS allow_credentials=False`, static `0 innerHTML` / `0 inline on*` / `0 CDN` verification, Luhn PAN/CVV/SSN/password/PHI zero-leak end-to-end DB audit, `<1ms` `EMERGENCY_ESCALATED` LLM bypass & booking lock, `EN`/`ES`/`VI` switching, async mid-stream barge-in cancellation metrics, XSS probe safety, and 8-thread SQLite WAL concurrency.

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
    Session -->|"Pre-DB / Pre-LLM Scrub"| Redactor["Luhn PCI / PHI Zero-Leak Redactor"]
    Redactor -->|"<1ms Safety Reflex"| Triage["EMERGENCY_ESCALATED Triage Gate"]
    Triage -->|"Safe Turns Only"| LLM["LLM Adapter: Local / OpenAI / Gemini"]
    LLM --> Tools["Safe Tool Executor"]
    Tools -->|"SQLite WAL + UNIQUE Slot Lock"| DB[("SQLite WAL: calls, transcripts, appointments, orders, escalations, sms")]
    Session -->|"text, language, sendDigits, end"| Caller
    WS -->|"POST /voice/handoff + HandoffData"| Handoff["TwiML Dial / Escalation Desk"]
    Session -->|"Live Telemetry Events"| Hub["WS /ws/dashboard"]
    Hub --> UI["Strict-CSP Operator Dashboard & Wire Inspector"]
```

### Repository Structure

```text
carerelay-twilio/
├── .github/workflows/ci.yml    # GitHub Actions CI (Python 3.11 & 3.13 pytest suite)
├── app/
│   ├── config.py               # Environment settings (Pydantic Settings)
│   ├── security.py             # HMAC-SHA1 X-Twilio-Signature validation (HTTP + WS + proxy headers)
│   ├── database.py             # SQLite WAL schema, auto-seeded clinic slots/orders, UNIQUE booking lock
│   ├── models.py               # Twilio ConversationRelay & RedactionReport Pydantic schemas
│   ├── triage.py               # <1ms EN/ES/VI red-flag triage, language detection & Luhn PCI/PHI redaction
│   ├── tools.py                # Safe booking, rescheduling, order lookup, language & escalation tools
│   ├── llm_adapters.py         # Dual-Brain Orchestrator (Safety Reflex + Local / OpenAI / Gemini)
│   ├── session.py              # WebSocket session controller, zero-leak scrubber & async barge-in cancel
│   ├── twilio_client.py        # Twilio REST client (Outbound Call & SMS) with local simulator mode
│   ├── telemetry.py            # Real-time WebSocket hub for /ws/dashboard
│   └── main.py                 # FastAPI routes, Strict CSP middleware, TwiML builders & static UI
├── static/                     # Zero-CDN, Zero-innerHTML Mission Control UI & Wire Frame Inspector
├── tests/                      # 39 unit, concurrency, security, redaction, triage & WebSocket tests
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
3. Call your Twilio number directly or click **`Trigger Outbound Call`** in the Dashboard. Full step-by-step setup instructions are documented in [DEVPOST_SUBMISSION.md](./DEVPOST_SUBMISSION.md).

---

## Security & Concurrency Controls

- **Exact `X-Twilio-Signature` Verification:** Implements Twilio's HMAC-SHA1 request signature validation for HTTP webhooks (`/voice/inbound`, `/voice/handoff`) and WebSocket handshakes (`/ws/conversation`), honoring `X-Forwarded-Proto` / `X-Forwarded-Host` and matching Twilio's official test vector (`RSOYDt4T1cUTdK1PDd93/VVr8B8=`). Rejects invalid signatures with HTTP `403` and WebSocket close `1008`.
- **Luhn PCI / PHI Zero-Leak Redaction:** Scrubs Luhn-verified payment cards, CVVs, SSNs, passwords/PINs, and explicit PHI (DOB/MRN) **before** persistence in SQLite, dashboard broadcasts, or LLM dispatch — verified end-to-end across all API endpoints and DB tables.
- **Strict CSP & Hardened Web Surface:** `Content-Security-Policy` locks scripts/styles to `'self'` with `object-src 'none'` and `frame-ancestors 'none'`, `CORS allow_credentials=False`, `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `0` external CDNs, `0` `innerHTML`, and `0` inline `on*`/`style=` attributes.
- **Transactional SQLite WAL Integrity:** Atomic `BEGIN IMMEDIATE` + partial `UNIQUE` constraints prevent concurrent double-booking race conditions (verified via 8-thread concurrent stress tests).
- **XML Attribute & Element Escaping:** All dynamic TwiML values are safely escaped via `xml.sax.saxutils.escape`.

---

## Transparency: Simulator Mode & AI-Assisted Engineering

- **Local Simulator & Deterministic Replay Mode:** Running without external credentials launches the complete Twilio ConversationRelay WebSocket state machine locally with auto-seeded clinic slots/prescriptions and simulated SMS/outbound call logging (clearly badged `ENGINE: LOCAL` and `TWILIO: SIMULATOR READY` in the UI header).
- **Human Accountability & AI-Assisted Workflow:** CareRelay is designed, engineered, and maintained by **Nguyen Thanh Nhan (`NGrey9`, VeriStack Studio)**. AI coding assistants were used to accelerate boilerplate, test-case expansion, and documentation drafting, while every ConversationRelay frame transition, Twilio HMAC vector, Luhn PCI/PHI redaction rule, Strict CSP header, DOM safety check, and 8-thread SQLite WAL concurrency invariant is verified deterministically by the `39/39` automated `pytest` suite and Playwright Chromium audits.

---

## Production Starter Kit (Live Polar.sh USD Checkout) & B2B Voice AI Sprints

CareRelay is **MIT-licensed and free forever (`$0`)** for local prototyping, education, and self-hosting. Teams building production Twilio ConversationRelay voice agents can also grab our turnkey commercial kit or fixed-price rollout:

- **Twilio Voice AI Relay Kit v1 — `$69` USD One-Time (Polar.sh MoR):** [Buy Twilio Voice AI Relay Kit ($69) via Polar.sh](https://buy.polar.sh/polar_cl_lQCagrg5vcx33pM8YhHHYizaX5S6OPuYpzZIx2wLcPw) — instant archive delivery with zero-dependency ConversationRelay patterns, global VAT/GST invoice, and 14-day refund guarantee ([Customer Portal](https://polar.sh/ngrey9-studio/portal)).
- **Custom Multilingual Voice AI & Twilio Rollout (`$950–$10,000` Fixed-Price SOW):** [Explore VeriStack Studio Services](https://ngrey9.github.io/veristack-studio/#services) · [nguyennhanqng123@gmail.com](mailto:nguyennhanqng123@gmail.com)

---

## Maintainer & License

- **Author:** Nguyen Thanh Nhan (`NGrey9`) — [VeriStack Studio](https://ngrey9.github.io/veristack-studio/)
- **Email:** [nguyennhanqng123@gmail.com](mailto:nguyennhanqng123@gmail.com)
- **Repository:** [https://github.com/NGrey9/carerelay-twilio](https://github.com/NGrey9/carerelay-twilio)
- **License:** [MIT License](./LICENSE) — Copyright © 2026 Nguyen Thanh Nhan (NGrey9 / VeriStack Studio)
