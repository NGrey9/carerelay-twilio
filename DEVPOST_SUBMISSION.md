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
A real-time Twilio ConversationRelay voice agent with sub-millisecond emergency red-flag triage, atomic double-booking-proof SQLite scheduling, true async barge-in cancellation, dynamic EN/VI/ES switching, and a Live Operator Mission Control Dashboard.

### Built With
`twilio`, `twilio-conversationrelay`, `python`, `fastapi`, `websockets`, `sqlite`, `openai`, `gemini`, `javascript`, `html5`, `css3`, `docker`

---

### Inspiration
Small clinics, urgent care desks, pharmacies, and service operations miss up to 30% of inbound phone calls during peak hours. Callers stuck in rigid IVR trees hang up—and worse, patients experiencing acute symptoms (chest pain, shortness of breath, allergic reactions) cannot wait five minutes on hold or fight a robotic phone menu.

Most demo voice bots simply pipe speech into an LLM without handling **natural human interruptions (barge-in)**, **atomic booking locks**, **multilingual mid-call switching**, or **deterministic clinical safety escalation**. We built **CareRelay** on **Twilio ConversationRelay** to demonstrate what a production-grade, life-safe, low-latency phone hotline should actually feel like.

### What It Does
**CareRelay** answers live inbound and outbound phone calls for a medical clinic & pharmacy desk (*Harbor Health Clinic*) over Twilio ConversationRelay:

1. **Natural Real-Time Conversation & True Barge-In (`interrupt`):** Streams token-by-token TTS chunks inside a cancellable async task. The instant a caller speaks over the agent, CareRelay cancels the active stream, truncates conversation memory to the exact `utteranceUntilInterrupt` prefix the caller actually heard (preventing context drift), and immediately responds to the new turn.
2. **Dual-Brain `<1ms` Emergency Red-Flag Triage & Structured Handoff (`end` + `handoffData`):** Before any LLM call, a deterministic safety layer screens every English, Vietnamese, and Spanish utterance for medical emergencies (chest pain, respiratory distress, stroke signs, severe bleeding, anaphylaxis). When triggered, it scrubs PCI/sensitive numbers (per Twilio's ConversationRelay PCI guidance), logs a P1 triage ticket, flashes a live alert on the Operator Dashboard, advises 911 if in immediate danger, and sends a structured `{"type": "end", "handoffData": "..."}` handoff that routes through `<Connect action="/voice/handoff">` to `<Dial>` an on-call triage nurse.
3. **Conflict-Free Atomic Scheduling & Instant SMS Confirmations:** Callers can check live availability, book, reschedule, or cancel appointments by voice or DTMF. Backed by SQLite `BEGIN IMMEDIATE` transactions and a partial `UNIQUE(provider, slot_start) WHERE status = 'booked'` index, CareRelay makes double-booking mathematically impossible—even under concurrent callers—and automatically offers alternative open slots plus sends SMS confirmation.
4. **Live Multilingual Switching (`language`) & Legacy IVR Bridge (`sendDigits`):** Callers can speak Vietnamese (`vi-VN`), Spanish (`es-MX`), or English (`en-US`)—or press DTMF `3`—and CareRelay emits real ConversationRelay `{"type": "language", "ttsLanguage": ..., "transcriptionLanguage": ...}` frames mid-call. Pressing `#` or asking for the pharmacy desk emits `{"type": "sendDigits", "digits": "2w401#"}` to navigate downstream PBX extensions.
5. **Live Operator Mission Control Dashboard + Interactive Browser Call Simulator + Judge Outbound-Call Trigger:** Operators and judges watch active calls, live transcripts, per-turn latency (ms), confidence scores, tool calls, SQLite schedule changes, and emergency alerts over `/ws/dashboard`. Anyone can also test the exact `/ws/conversation` protocol directly in the browser (with DTMF keypad, barge-in button, Web Speech API mic/TTS, and 4 one-click scenarios) OR trigger a real outbound phone call via `POST /api/calls/outbound`.

### How We Built It
- **Twilio Voice + ConversationRelay (`app/main.py`, `app/session.py`):**
  - `POST /voice/inbound` validates `X-Twilio-Signature` (HMAC-SHA1 with reverse-proxy `X-Forwarded-Proto`/`X-Forwarded-Host` support) and returns TwiML `<Connect action=".../voice/handoff"><ConversationRelay url="wss://.../ws/conversation" interruptible="any" welcomeGreetingInterruptible="any" dtmfDetection="true" transcriptionProvider="Deepgram" ttsProvider="Google" .../></Connect>`.
  - `WS /ws/conversation` implements every Twilio ConversationRelay incoming event (`setup`, `prompt`, `interrupt`, `dtmf`, `error`) and outgoing control event (`text`, `language`, `sendDigits`, `end`).
  - `POST /voice/handoff` receives Twilio's post-session callback (`SessionStatus`, `HandoffData`) and responds with routing TwiML (`<Say>` + `<Dial>` or `<Hangup/>`).
- **Pluggable Multi-LLM Engine with Zero-Downtime Fallback (`app/llm_adapters.py`):** Supports **OpenAI** (`gpt-4o-mini`) and **Google Gemini** (`gemini-2.5-flash`) with native tool-calling loops via async `httpx`, plus a zero-API-key `<5ms` **Deterministic Local Engine** that enables 100% offline automated testing and acts as an automatic circuit-breaker fallback if an upstream LLM API times out mid-call.
- **SQLite Atomic Persistence (`app/database.py`):** WAL-mode SQLite storing calls, transcripts, tool audit logs, provider slots, conflict-free appointments, prescriptions/orders (`RX-4091`, `RX-5512`, `ORD-8821`, `TKT-305`), escalations, and SMS outbox records.
- **Real-Time Telemetry Dashboard (`app/telemetry.py`, `static/`):** Vanilla HTML/CSS/JS dark-mode Mission Control console connected over `/ws/dashboard` with an embedded ConversationRelay WebSocket client and Raw Protocol Wire Inspector.

### Challenges We Ran Into
- **Preventing Context Drift on Barge-In:** Simply stopping TTS playback isn't enough—if the LLM thinks it finished saying a 40-word list of slots when the caller interrupted after word 8, subsequent turns become confused. Tracking `utteranceUntilInterrupt` and rewriting the committed assistant turn in memory solved this cleanly.
- **Reverse-Proxy `X-Twilio-Signature` Validation:** Behind ngrok or cloud proxies, `request.url` often arrives as `http://` while Twilio signed `https://` (or `wss://` for ConversationRelay handshakes). Implementing `reconstruct_external_url` with `X-Forwarded-Proto`/`X-Forwarded-Host` and matching Twilio's official `RequestValidator` test vector (`RSOYDt4T1cUTdK1PDd93/VVr8B8=`) eliminated signature mismatches.
- **Concurrent Double-Booking Under Load:** Checking availability in Python before inserting leaves a race window. Moving uniqueness into a SQLite partial unique index (`WHERE status = 'booked'`) inside `BEGIN IMMEDIATE` transactions guaranteed atomic consistency across concurrent callers.

### Accomplishments That We're Proud Of
- **100% Twilio ConversationRelay Protocol Fidelity** across all incoming (`setup`, `prompt`, `interrupt`, `dtmf`, `error`) and outgoing (`text`, `language`, `sendDigits`, `end`) message types, verified live in the Raw Protocol Wire Inspector and automated tests.
- **22/22 Automated `pytest` Suite Passing** covering byte-for-byte Twilio signature validation, TwiML XML compliance, 8-thread concurrent anti-double-booking stress testing, real async mid-stream barge-in cancellation, multilingual auto-switching, PCI redaction, and live Dashboard WebSocket telemetry.
- **Instant Judge Experience:** Works both over a real Twilio PSTN phone number (inbound & outbound trigger) AND zero-cost right inside the browser simulator with no setup friction.

### What We Learned
Designing for voice is fundamentally different from text chat: responses must stay under 2–3 crisp spoken sentences without markdown symbols, interruptions must be first-class state transitions rather than edge cases, and safety-critical triage should never rely solely on probabilistic LLM latency.

### What's Next for CareRelay
- Direct EHR/FHIR & Google Calendar / Cal.com connectors alongside SQLite.
- Twilio Flex TaskRouter queue integration using the structured `HandoffData` payload already emitted on `end`.
- Real-time caller sentiment & acoustic urgency scoring on the Live Operator Dashboard.

---

## 3-Minute YouTube Demo Video Script (Under 180 Seconds)

> **Judging Tip:** Devpost judges explicitly reward showing a **live working call within the first 10–15 seconds**. Open straight on the split screen (Phone/Simulator + Live Operator Dashboard).

| Timestamp | Visual on Screen | Narration / Action |
|---|---|---|
| **0:00 – 0:15** | Full-screen CareRelay Live Operator Dashboard (`http://localhost:8000` or live deployed URL). Place live phone call to the Twilio US number (on speakerphone) **or** click `📅 Book + Interrupt + Reschedule`. | *"Hi! This is **CareRelay**, a multilingual Voice AI receptionist and emergency triage agent built on **Twilio ConversationRelay**. Let's jump straight into a live call."* (Hear CareRelay's greeting immediately within 10 seconds!) |
| **0:15 – 0:55** | Caller asks for Dr. Sarah Chen's open slots → **interrupts mid-sentence (barge-in)** → books `10:30 AM` → tries to double-book `10:30 AM` → reschedules to `2:00 PM`. Highlight the yellow `INTERRUPT` badge, SQLite Schedule updating live, and SMS confirmation popping up. | *"Notice two things happening live on our Operator Dashboard: when I interrupt CareRelay mid-sentence, it cancels the streaming TTS task immediately and trims its memory to the exact `utteranceUntilInterrupt` words I heard. Then it books Dr. Sarah Chen atomically in SQLite with a partial UNIQUE lock so concurrent callers can never double-book—and sends an instant SMS confirmation."* |
| **0:55 – 1:30** | Click `💊 Rx Lookup + Pharmacy sendDigits` or press DTMF `2` then `#`. Zoom briefly on the **Raw Wire Protocol** log showing `{"type":"dtmf","digit":"#"}` → `{"type":"sendDigits","digits":"2w401#"}`. Then speak Vietnamese (`"Xin chào, kiểm tra giúp tôi đơn thuốc RX-5512"`) and show `{"type":"language","ttsLanguage":"vi-VN","transcriptionLanguage":"vi-VN"}`. | *"CareRelay uses the full ConversationRelay protocol—not just text. Callers can look up prescriptions like RX-4091, press pound to trigger outbound `sendDigits` into a legacy pharmacy PBX, or simply speak Vietnamese or Spanish and watch CareRelay emit a live `language` switch frame mid-call."* |
| **1:30 – 2:10** | Trigger Emergency Triage (`"Help, I have severe chest pain and shortness of breath!"` — optionally with a dummy card number to show PCI scrubbing). Red pulsing **EMERGENCY TRIAGE ESCALATION** banner fires immediately; Raw Wire shows `{"type":"end","handoffData":"..."}`. | *"For life-safety calls, you can't wait on LLM round-trips or risk hallucinations. CareRelay runs a deterministic sub-millisecond red-flag triage layer in front of OpenAI and Gemini. Chest pain triggers an immediate P1 alert, redacts any PCI numbers, advises 911, and emits a ConversationRelay `end` frame with structured `handoffData` so Twilio's `<Connect action='/voice/handoff'>` dials our on-call triage nurse with full context."* |
| **2:10 – 2:45** | Quick pan over architecture (`app/main.py`, `app/session.py`, `app/security.py`), click `📞 Trigger Outbound Call` modal, and run `pytest -v` in terminal showing 22/22 passing tests. | *"Under the hood, CareRelay runs on Python 3.13, FastAPI, WebSockets, and SQLite, validates `X-Twilio-Signature` HMAC-SHA1 on both HTTP webhooks and WebSocket handshakes, supports OpenAI, Gemini, or a zero-key local fallback, and ships with 22 automated tests covering concurrent double-booking and full ConversationRelay lifecycles."* |
| **2:45 – 2:58** | Final dashboard shot + GitHub repo URL + Live Phone Number overlay. | *"Call our live Twilio number or try the built-in Browser Call Simulator right in the repo. Thank you for watching CareRelay!"* |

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
1. Log into [Twilio Console](https://console.twilio.com/) and ensure **ConversationRelay** is enabled on your account (Voice → Settings → General / ConversationRelay onboarding if prompted).
2. Go to **Phone Numbers → Manage → Buy a number** and purchase a Voice + SMS capable US number (~$1.15/month).
3. Open **Phone Numbers → Manage → Active numbers → [Your Number]**.
4. Under **Voice Configuration**:
   - **Configure with:** `Webhook, TwiML Bin, Function, Studio Flow, Proxy Service`
   - **A call comes in:** `Webhook`
   - **URL:** `https://<your-public-domain>/voice/inbound`
   - **HTTP:** `HTTP POST`
5. Click **Save configuration**.

### 4. Verify Live Inbound & Judge Outbound Calls
- **Inbound test:** Call your Twilio number from any phone. Watch the live call appear instantly on `https://<your-public-domain>/` with real-time transcript, latency metrics, tool calls, and SMS confirmation!
- **Judge Outbound-Call Trigger:** Open the Dashboard, click **`📞 Trigger Outbound Call`**, enter any verified phone number, and CareRelay invokes Twilio REST API (`POST /2010-04-01/Accounts/{SID}/Calls.json`) pointing directly at `/voice/inbound`.
- **Zero-Cost Fallback for Judges:** Even without calling a US number internationally, judges can open the deployed Dashboard URL and click any of the 4 Guided Demo Scenarios or speak directly through the Interactive Browser Call Simulator over `/ws/conversation`.
