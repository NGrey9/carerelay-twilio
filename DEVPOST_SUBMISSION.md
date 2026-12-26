# Devpost Submission — Twilio Voice AI Hackathon

> **Hackathon:** Twilio Voice AI Hackathon (`https://twilio.devpost.com/`)  
> **Track:** Track 1 — The Voice AI Agent / Phone Hotline ($7,500 First Place / $3,000 Second Place / 6× $1,500 Honorable Mentions)  
> **Submission Deadline:** January 25, 2027 @ 5:00 PM PST (`2027-01-26 01:00 UTC`)  
> **Author:** Nguyen Thanh Nhan (`NGrey9`, [VeriStack Studio](https://ngrey9.github.io/veristack-studio/)) — `nguyennhanqng123@gmail.com`  
> **Repository:** `https://github.com/NGrey9/carerelay-twilio`  
> **License:** MIT Open-Source License (included in `LICENSE`)

---

## Copy-Paste Devpost Project Form

### Project Name
**CareRelay — Zero-Latency Multilingual Voice AI Receptionist & Emergency Triage Agent**

### Tagline (Short Description)
A real-time Twilio ConversationRelay voice agent with `<1ms` emergency red-flag escalation (`EMERGENCY_ESCALATED`), Luhn PCI/PHI zero-leak redaction, SQLite WAL atomic double-booking-proof scheduling, true async barge-in cancellation, dynamic EN/ES/VI switching, and a Strict-CSP Browser Call Simulator + Wire Frame Inspector.

### Built With
`twilio`, `twilio-conversationrelay`, `python`, `fastapi`, `websockets`, `sqlite`, `openai`, `gemini`, `javascript`, `html5`, `css3`, `docker`

---

### Inspiration
Small clinics, urgent care desks, pharmacies, and service operations miss up to 30% of inbound phone calls during peak hours. Callers stuck in rigid IVR trees hang up—and worse, patients experiencing acute symptoms (chest pain, trouble breathing, allergic reactions) cannot wait five minutes on hold or let an LLM casually book a routine appointment next Tuesday.

Most demo voice bots simply pipe speech into an LLM without handling **natural human interruptions (barge-in)**, **atomic booking locks**, **Luhn PCI/PHI zero-leak scrubbing**, **multilingual mid-call switching**, or **deterministic clinical safety escalation**. We built **CareRelay** on **Twilio ConversationRelay** to show what a production-grade, life-safe, low-latency phone hotline should actually feel like—and made every capability testable in one click right in the browser with zero paid account friction.

### What It Does
**CareRelay** answers live inbound and outbound phone calls for a medical clinic & pharmacy desk (*Harbor Health Clinic*) over Twilio ConversationRelay:

1. **Multilingual Voice Booking (`EN` / `ES` / `VI`) & SQLite WAL Atomic Slot Locking:** Callers speak English (`en-US`), Spanish (`es-MX`), or Vietnamese (`vi-VN`)—or press DTMF `3`—and CareRelay emits real ConversationRelay `{"type": "language", "ttsLanguage": ..., "transcriptionLanguage": ...}` frames mid-call while booking real clinic slots inside `BEGIN IMMEDIATE` SQLite WAL transactions backed by a partial `UNIQUE(provider, slot_start) WHERE status = 'booked'` index (0 double-bookings under 8-thread contention) plus instant SMS confirmation.
2. **True Async Mid-Sentence Barge-In (`interrupt`):** Streams spoken token chunks inside a cancellable `asyncio.Task`. The instant a caller speaks over the agent, CareRelay cancels unsent TTS frames immediately, tracks `chunks_sent` vs `chunks_cancelled`, truncates committed assistant memory strictly to `utteranceUntilInterrupt` (eliminating context drift), and answers the new utterance cleanly.
3. **Luhn-Aware PCI / PHI Zero-Leak Redaction:** Before touching SQLite, dashboard broadcasts, or LLM prompts, CareRelay detects and scrubs Luhn-validated payment card PANs, CVVs, SSNs, passwords/PINs, and explicit PHI (DOB/MRN) — verified live in a side-by-side **Raw Blocked vs. Persisted SQLite DB Proof Card** (`0` raw secrets in DB).
4. **Dual-Brain `<1ms` Red-Flag Emergency Escalation (`EMERGENCY_ESCALATED`):** Before any LLM call, a deterministic safety reflex screens English, Spanish, and Vietnamese utterances for cardiac/respiratory/neurological emergencies (`chest pain`, `trouble breathing`, `đau ngực`, `dolor de pecho`). When triggered, it sets `EMERGENCY_ESCALATED`, **blocks LLM routine booking (`0` appointments created)**, flashes a pulsing dashboard alert, advises 911 if in immediate danger, and sends `{"type": "end", "handoffData": "..."}` so `<Connect action="/voice/handoff">` dials an on-call triage nurse.
5. **Strict-CSP Live Operator Dashboard, Browser Call Simulator & Wire Frame Inspector:** Operators and judges inspect exact bidirectional `/ws/conversation` JSON frames (`setup`, `prompt`, `interrupt`, `text`, `language`, `dtmf`, `sendDigits`, `end`), run **4 1-click real-world clinical scenarios**, book real SQLite WAL slots via voice in `EN`/`ES`/`VI`, use the DTMF keypad & Web Speech API mic/TTS, or trigger live outbound calls (`POST /api/calls/outbound`).

### How We Built It
- **Twilio Voice + ConversationRelay (`app/main.py`, `app/session.py`):**
  - `POST /voice/inbound` validates `X-Twilio-Signature` (HMAC-SHA1 with reverse-proxy `X-Forwarded-Proto`/`X-Forwarded-Host` support) and returns TwiML `<Connect action=".../voice/handoff"><ConversationRelay url="wss://.../ws/conversation" interruptible="any" welcomeGreetingInterruptible="any" dtmfDetection="true" transcriptionProvider="Deepgram" ttsProvider="Google" .../></Connect>`.
  - `WS /ws/conversation` implements every Twilio ConversationRelay incoming event (`setup`, `prompt`, `interrupt`, `dtmf`, `error`) and outgoing control event (`text`, `language`, `sendDigits`, `end`).
  - `POST /voice/handoff` receives Twilio's post-session callback (`SessionStatus`, `HandoffData`) and responds with XML-escaped routing TwiML (`<Say>` + `<Dial>` or `<Hangup/>`).
- **Pre-DB Zero-Leak Redactor & `<1ms` Safety Reflex (`app/triage.py`, `app/llm_adapters.py`):** Luhn mod-10 card detection + CVV/SSN/password/PHI scrubbing executes before memory/SQLite persistence or LLM dispatch, followed by deterministic multilingual emergency gating that sets `EMERGENCY_ESCALATED` and blocks routine scheduling even when OpenAI (`gpt-4o-mini`) or Gemini (`gemini-2.5-flash`) is active.
- **SQLite WAL Atomic Persistence (`app/database.py`):** WAL-mode SQLite storing calls, transcripts, tool audit logs, provider slots, conflict-free appointments, prescriptions/orders (`RX-4091`, `RX-5512`, `ORD-8821`, `TKT-305`), escalations, and SMS outbox records.
- **Hardened Zero-CDN Frontend (`static/`):** Pure DOM API rendering (`0` `innerHTML`, `0` inline `on*`/`style=`, `0` external CDNs) under Strict CSP (`default-src 'self'; script-src 'self'; style-src 'self'; object-src 'none'; frame-ancestors 'none'`) and `CORS allow_credentials=False`.

### Challenges We Ran Into
- **Preventing Context Drift on Barge-In:** Simply stopping TTS playback isn't enough—if the LLM thinks it finished listing 40 words of open slots when the caller interrupted after chunk #2, subsequent turns lose alignment. Cancelling the `asyncio.Task` mid-flight, tracking `chunks_cancelled`, and rewriting committed assistant memory to `utteranceUntilInterrupt` solved this cleanly.
- **Zero-Leak Redaction Across Every Persistence Layer:** Redacting only inside escalation payloads still risked leaking card numbers or passwords into transcript history or tool-call audit tables. Moving Luhn PCI/PHI redaction to the WebSocket ingress boundary and recursively sanitizing tool arguments guaranteed `0` raw secrets anywhere in SQLite.
- **Spanish vs. Vietnamese Diacritic Collision:** Shared acute accents (`á`, `é`, `í`, `ó`, `ú`) can cause naive regex language detectors to confuse Spanish medical terms (`médica`, `cardiología`) with Vietnamese. Separating distinctively Vietnamese diacritics and vocabulary ensured crisp `en-US` / `es-MX` / `vi-VN` detection.
- **Concurrent Double-Booking Under Load:** Checking availability in Python leaves a race window. Enforcing a SQLite WAL partial unique index (`WHERE status = 'booked'`) inside `BEGIN IMMEDIATE` transactions eliminated race conditions under 8-thread load.

### Accomplishments That We're Proud Of
- **100% Twilio ConversationRelay Protocol Fidelity** across all incoming (`setup`, `prompt`, `interrupt`, `dtmf`, `error`) and outgoing (`text`, `language`, `sendDigits`, `end`) message types, visible live in the dedicated **Wire Frame Inspector**.
- **38/38 Automated `pytest` Suite Passing** + **Playwright Chromium Desktop (`1440×900`) & Mobile (`390×844`) Audit** (`0` console/page/network/overflow errors, live XSS probe passed) covering byte-for-byte Twilio HMAC validation, Strict CSP, `0 innerHTML` static check, Luhn PCI/PHI zero-leak DB proof, `EMERGENCY_ESCALATED` LLM bypass, 8-thread SQLite WAL concurrency, and mid-stream barge-in cancellation.
- **Zero-Friction 3-Minute Judge Experience:** Works over a live Twilio PSTN phone number AND 100% locally inside the browser simulator with 4 one-click clinical proof scenarios.

### What We Learned
Designing for clinical voice AI means treating interruptions, PII/PCI zero-leak boundaries, deterministic emergency gating, and atomic database constraints as first-class protocol invariants—never afterthoughts left to prompt engineering alone.

### What's Next for CareRelay
- Direct EHR/FHIR & Google Calendar / Cal.com connectors alongside SQLite WAL.
- Twilio Flex TaskRouter queue integration using the structured `HandoffData` payload (`clinicalFlag: "EMERGENCY_ESCALATED"`) already emitted on `end`.
- Real-time acoustic urgency & caller sentiment telemetry on the Live Operator Dashboard.

---

## 3-Minute YouTube Demo Video Script (Under 180 Seconds)

> **Judging Tip:** Devpost judges reward showing a **live working call within the first 10–15 seconds**. Open straight on CareRelay's Mission Control Dashboard (`http://127.0.0.1:8000`) with the full-width Wire Frame Inspector visible below.

| Timestamp | Visual on Screen | Narration / Action |
|---|---|---|
| **0:00 – 0:15** | Full-screen CareRelay Live Operator Dashboard. Click **Scenario 1: Multilingual Booking (`EN / ES / VI`)** (or dial the live Twilio US number on speakerphone). | *"Hi! This is **CareRelay**, a multilingual Voice AI receptionist and clinical emergency triage agent on **Twilio ConversationRelay**. Let's jump straight into a live call."* |
| **0:15 – 0:50** | Watch Scenario 1 switch `en-US` → `es-MX` → `vi-VN` in the **Wire Frame Inspector** (`{"type":"language",...}`) and atomically lock a doctor slot in the **SQLite WAL** tab with SMS confirmation. | *"Watch the live Wire Frame Inspector: CareRelay emits native ConversationRelay `language` frames mid-call across English, Spanish, and Vietnamese, and locks a real doctor slot atomically in SQLite WAL with a partial UNIQUE constraint so concurrent callers can never double-book."* |
| **0:50 – 1:25** | Click **Scenario 2: Mid-Sentence Barge-In / Interrupt**. Highlight the amber **Live Mid-Sentence Barge-In Cut Proof** card showing exact `interrupt` frame JSON + server-cancelled TTS chunks, followed by immediate `RX-4091` lookup. | *"Real callers interrupt. When the caller talks over chunk #2, CareRelay receives Twilio's `interrupt` frame, cancels the remaining async TTS chunks immediately, trims assistant memory to `utteranceUntilInterrupt`, and answers the prescription lookup cleanly."* |
| **1:25 – 1:55** | Click **Scenario 3: PCI / PHI Zero-Leak Redaction**. Zoom on the side-by-side **Raw Blocked vs. Persisted SQLite DB Proof Card** (`VERIFIED: 0 RAW SECRETS IN SQLITE DB`). | *"Twilio forbids PCI data in ConversationRelay handoffs. When a caller reads a Luhn Visa card, CVV, SSN, password, and DOB, CareRelay scrubs every secret before SQLite or any LLM sees it—proven side-by-side against the live database record."* |
| **1:55 – 2:30** | Click **Scenario 4: Red-Flag Emergency Escalation**. Caller reports chest pain & trouble breathing while asking to book a routine slot. Red `EMERGENCY_ESCALATED` banner pulses; proof card shows `ROUTINE BOOKING BLOCKED (0 BOOKED)` and exact `end.handoffData` JSON. | *"For life-safety calls, you cannot risk LLM latency or hallucinated bookings. CareRelay's sub-millisecond Safety Reflex bypasses the LLM completely, blocks routine scheduling, sets `EMERGENCY_ESCALATED`, advises 911, and emits ConversationRelay's `end` frame so `/voice/handoff` dials our on-call nurse."* |
| **2:30 – 2:58** | Pan over Strict CSP badge, `Trigger Outbound Call` modal, and run `pytest -v` showing `38/38 PASSED`. | *"CareRelay runs on Python 3.13, FastAPI, WebSockets, and SQLite WAL with `X-Twilio-Signature` HMAC validation, Strict CSP, zero `innerHTML`, and 38 automated tests. Try it in one command or over live Twilio PSTN—thank you!"* |

---

## Step-by-Step Guide: Connecting a Live Twilio Phone Number for Judging

### 1. Deploy CareRelay to a Public HTTPS Endpoint
Choose either **Fly.io / Render / Railway** (using the included `Dockerfile`) or **ngrok** for fast local testing:

```bash
# Option A: Local + ngrok
uvicorn app.main:app --host 0.0.0.0 --port 8000
ngrok http 8000
# Copy the HTTPS URL, e.g. https://abcd-1234.ngrok-free.app
```

```bash
# Option B: Docker container (Fly.io / Render / Cloud Run)
docker build -t carerelay-voice-ai .
docker run -p 8000:8000 --env-file .env carerelay-voice-ai
```

### 2. Configure `.env`
Copy `.env.example` to `.env` and set:
```dotenv
PUBLIC_BASE_URL="https://<your-public-domain>"
TWILIO_ACCOUNT_SID="ACxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx"
TWILIO_AUTH_TOKEN="your_twilio_auth_token"
TWILIO_PHONE_NUMBER="+1XXXXXXXXXX"
ESCALATION_HUMAN_NUMBER="+1YYYYYYYYYY"
TWILIO_VALIDATE_SIGNATURE=true

# Optional: plug in OpenAI or Gemini (leave blank for deterministic local engine)
LLM_PROVIDER="auto"
OPENAI_API_KEY="sk-..."
# GEMINI_API_KEY="AIza..."
```

### 3. Purchase & Wire a Twilio Phone Number
1. Log into [Twilio Console](https://console.twilio.com/) and ensure **ConversationRelay** is enabled on your account.
2. Go to **Phone Numbers → Manage → Buy a number** and purchase a Voice + SMS capable US number.
3. Open **Phone Numbers → Manage → Active numbers → [Your Number]**.
4. Under **Voice Configuration**:
   - **Configure with:** `Webhook, TwiML Bin, Function, Studio Flow, Proxy Service`
   - **A call comes in:** `Webhook`
   - **URL:** `https://<your-public-domain>/voice/inbound`
   - **HTTP:** `HTTP POST`
5. Click **Save configuration**.

### 4. Verify Live Inbound, Judge Outbound & Zero-Cost Browser Simulator
- **Inbound test:** Call your Twilio number from any phone and watch the live call appear on `https://<your-public-domain>/`.
- **Judge Outbound-Call Trigger:** Click **`Trigger Outbound Call`** in the Dashboard (`POST /api/calls/outbound`).
- **Zero-Cost Local Simulator:** Open `http://127.0.0.1:8000/` with zero Twilio credentials and click all 4 one-click Clinical Judge Scenarios directly against `/ws/conversation`.
