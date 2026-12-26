"""Hardened security, strict CSP, zero-innerHTML, PCI/PHI zero-leak, multilingual, and emergency tests."""

from __future__ import annotations

import asyncio
import json
import re
import sqlite3
import time
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from fastapi.middleware.cors import CORSMiddleware

from app.config import Settings
from app.database import CareRelayDatabase
from app.llm_adapters import ConversationMemory, DualBrainAgentOrchestrator
from app.security import compute_twilio_signature
from app.tools import CareRelayToolExecutor
from app.triage import detect_language_preference, is_luhn_valid, redact_sensitive
from app.twilio_client import TwilioRestClient

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"


def _collect_turn_frames(ws, *, expect_end: bool = False):
    frames = []
    while True:
        msg = ws.receive_json()
        frames.append(msg)
        if expect_end and msg["type"] == "end":
            break
        if not expect_end and msg["type"] == "text" and msg.get("last") is True:
            break
    return frames


def test_strict_csp_and_security_headers_on_dashboard_and_api(make_client):
    """Dashboard HTML, static JS/CSS, and JSON APIs must all enforce Strict CSP and hardening headers."""
    client, _, _ = make_client()
    for path in ("/", "/health", "/static/app.js", "/static/styles.css"):
        resp = client.get(path)
        assert resp.status_code == 200
        csp = resp.headers.get("content-security-policy", "")
        assert "default-src 'self'" in csp
        assert "script-src 'self'" in csp
        assert "style-src 'self'" in csp
        assert "object-src 'none'" in csp
        assert "frame-ancestors 'none'" in csp
        assert "unsafe-inline" not in csp
        assert "unsafe-eval" not in csp
        assert resp.headers.get("x-content-type-options") == "nosniff"
        assert resp.headers.get("x-frame-options") == "DENY"
        assert resp.headers.get("referrer-policy") == "no-referrer"


def test_cors_allow_credentials_strictly_false(make_client):
    """CORS middleware must strictly keep allow_credentials=False."""
    client, app, _ = make_client()
    cors_entries = [m for m in app.user_middleware if m.cls is CORSMiddleware]
    assert len(cors_entries) == 1
    assert cors_entries[0].kwargs.get("allow_credentials") is False

    resp = client.get("/health", headers={"Origin": "https://judge.example.com"})
    assert resp.status_code == 200
    assert resp.headers.get("access-control-allow-credentials", "").lower() != "true"


def test_static_frontend_zero_innerhtml_zero_inline_handlers_zero_cdn():
    """Static audit: 0 innerHTML/DOM sinks, 0 inline on*/style=, 0 external CDNs across static/."""
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    js = (STATIC_DIR / "app.js").read_text(encoding="utf-8")
    css = (STATIC_DIR / "styles.css").read_text(encoding="utf-8")

    # 1. Zero innerHTML / dangerous DOM HTML sinks in JS
    for forbidden in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function"):
        assert forbidden not in js, f"Forbidden DOM sink found in app.js: {forbidden}"

    # 2. Zero inline on*= handlers and zero inline style= attributes in HTML
    assert re.search(r"\son[a-z]+\s*=", html, re.IGNORECASE) is None, "Inline on*= attribute found in index.html"
    assert re.search(r"\sstyle\s*=", html, re.IGNORECASE) is None, "Inline style= attribute found in index.html"

    # 3. Zero external CDNs or remote scripts/stylesheets/fonts across static/
    cdn_patterns = (
        "cdn.jsdelivr.net",
        "unpkg.com",
        "cdnjs.cloudflare.com",
        "fonts.googleapis.com",
        "fonts.gstatic.com",
        "stackpath.bootstrapcdn.com",
        "code.jquery.com",
        "https://",
        "http://",
    )
    for asset_name, text in (("index.html", html), ("styles.css", css)):
        # Allow data:image/svg+xml xmlns namespace only in the favicon href
        scrubbed = text.replace("http://www.w3.org/2000/svg", "")
        for pat in cdn_patterns:
            assert pat not in scrubbed, f"External reference '{pat}' found in {asset_name}"

    for pat in cdn_patterns[:7]:
        assert pat not in js, f"External CDN '{pat}' found in app.js"

    # 4. Verify all 4 clinical judge scenarios & Wire Frame Inspector exist in index.html
    for expected_id in (
        'data-scenario="multilingual_booking"',
        'data-scenario="barge_in_interrupt"',
        'data-scenario="pci_redaction"',
        'data-scenario="emergency_escalation"',
        'id="wireLog"',
        'id="pciProofCard"',
        'id="bargeInProofCard"',
        'id="emergencyProofCard"',
    ):
        assert expected_id in html


def test_luhn_validator_known_valid_and_invalid_pans():
    """Verify Luhn mod-10 checksum on standard Visa, Mastercard, Amex test PANs and rejects invalid numbers."""
    assert is_luhn_valid("4242 4242 4242 4242") is True
    assert is_luhn_valid("4111-1111-1111-1111") is True
    assert is_luhn_valid("5500000000000004") is True
    assert is_luhn_valid("378282246310005") is True
    # Tampered check digit
    assert is_luhn_valid("4242 4242 4242 4241") is False
    # Phone number (<13 digits) must not be flagged as PAN
    assert is_luhn_valid("+14155550142") is False


def test_pci_phi_redaction_comprehensive_patterns_and_no_false_positives():
    """Scrub Luhn PAN, SSN, CVV, password, PHI DOB/MRN while leaving appointment timestamps and RX codes intact."""
    raw = (
        "My Visa is 4242 4242 4242 4242, CVV 918, SSN 123-45-6789, password ClinicPass!2027, "
        "DOB 1988-04-12, MRN MRN-88991. Please book 2027-01-20T10:30 or check RX-4091 for +14155550142."
    )
    report = redact_sensitive(raw)
    assert report.redacted is True
    assert report.luhn_cards_blocked == 1
    assert report.redaction_count >= 6
    assert "PCI_CARD_LUHN" in report.categories
    assert "PCI_CVV" in report.categories
    assert "SSN" in report.categories
    assert "AUTH_SECRET" in report.categories
    assert "PHI_DOB" in report.categories
    assert "PHI_ID" in report.categories

    for secret in ("4242", "918", "123-45-6789", "ClinicPass", "!2027", "1988-04-12", "MRN-88991"):
        assert secret not in report.clean_text

    # Safe clinic identifiers must remain completely intact
    assert "2027-01-20T10:30" in report.clean_text
    assert "RX-4091" in report.clean_text
    assert "+14155550142" in report.clean_text


def test_password_special_chars_zero_suffix_leak_and_punctuation_preservation():
    """Passwords containing !, ?, @, # must redact completely with 0 suffix leakage while keeping trailing punctuation."""
    r1 = redact_sensitive("My password is ClinicPass!2027, DOB 1988-04-12.")
    assert r1.clean_text == "My password [REDACTED-SECRET], DOB [REDACTED-PHI-DOB]."
    assert "ClinicPass" not in r1.clean_text
    assert "!2027" not in r1.clean_text

    r2 = redact_sensitive("Keep this quiet: password TopSecret!99.")
    assert r2.clean_text == "Keep this quiet: password [REDACTED-SECRET]."
    assert "TopSecret" not in r2.clean_text
    assert "!99" not in r2.clean_text

    r3 = redact_sensitive("My passcode is P@ss?Word!#99? Thanks!")
    assert r3.clean_text == "My passcode [REDACTED-SECRET]? Thanks!"
    for leaked in ("P@ss", "Word", "!#99", "@"):
        assert leaked not in r3.clean_text

    # Plain question without an actual secret must not trigger false redaction
    r4 = redact_sensitive("What is my password?")
    assert r4.redacted is False
    assert r4.clean_text == "What is my password?"


def test_pci_phi_zero_leak_e2e_persisted_sqlite_clean(make_client):
    """End-to-end WS call with Luhn PAN + CVV + SSN + password leaves ZERO raw secrets anywhere in SQLite."""
    client, app, _ = make_client(stream_token_delay_ms=0)
    call_sid = "CA_PCI_ZEROLEAK_01"
    raw_prompt = (
        "My Visa is 4242 4242 4242 4242, CVV 918, SSN 123-45-6789, password TopSecret!99, "
        "DOB 1990-05-14. Check RX-4091 please."
    )

    with client.websocket_connect("/ws/conversation") as ws:
        ws.send_json({"type": "setup", "callSid": call_sid, "from": "+14155550101", "callerName": "Alex Rivera"})
        ws.send_json({"type": "prompt", "voicePrompt": raw_prompt, "lang": "en-US", "last": True})
        frames = _collect_turn_frames(ws)
        spoken = "".join(f["token"] for f in frames if f["type"] == "text")
        assert "RX-4091" in spoken
        assert "redacted" in spoken.lower()

    # Strip volatile timestamp & latency fields so 3-digit CVV checks never collide with ISO microseconds
    def _strip_volatile(obj):
        if isinstance(obj, dict):
            return {
                k: _strip_volatile(v)
                for k, v in obj.items()
                if not k.endswith("_at") and "latency" not in k
            }
        if isinstance(obj, list):
            return [_strip_volatile(item) for item in obj]
        return obj

    detail_data = client.get(f"/api/calls/{call_sid}").json()
    snapshot_data = client.get("/api/dashboard/snapshot").json()
    detail_json = json.dumps(_strip_volatile(detail_data))
    snapshot_json = json.dumps(_strip_volatile(snapshot_data))
    for forbidden in ("4242", "918", "123-45-6789", "TopSecret", "!99", "1990-05-14"):
        assert forbidden not in detail_json, f"Leak '{forbidden}' found in /api/calls/{call_sid}"
        assert forbidden not in snapshot_json, f"Leak '{forbidden}' found in /api/dashboard/snapshot"

    prompt_turns = [t for t in detail_data["transcript"] if t["role"] == "caller" and t["event_type"] == "prompt"]
    assert len(prompt_turns) == 1
    assert "password [REDACTED-SECRET]," in prompt_turns[0]["content"]
    assert "!99" not in prompt_turns[0]["content"]

    assert "[REDACTED-CARD]" in detail_json
    assert "[REDACTED-CVV]" in detail_json
    assert "[REDACTED-ID]" in detail_json
    assert "[REDACTED-SECRET]" in detail_json
    assert "[REDACTED-PHI-DOB]" in detail_json

    metrics = app.state.db.get_dashboard_metrics()
    assert metrics["redactions_blocked"] >= 5


def test_red_flag_emergency_sets_flag_and_blocks_routine_booking_and_bypasses_llm(tmp_path, monkeypatch):
    """Chest pain + trouble breathing MUST bypass LLM completely, set EMERGENCY_ESCALATED, and block booking."""
    settings = Settings(
        database_path=str(tmp_path / "emergency_block.db"),
        llm_provider="openai",
        openai_api_key="sk-must-never-be-called",
    )
    db = CareRelayDatabase(settings.resolved_db_path())
    tools = CareRelayToolExecutor(db, TwilioRestClient(settings, db))
    orchestrator = DualBrainAgentOrchestrator(settings, tools)

    class FailIfCalledClient:
        def __init__(self, *args, **kwargs):
            raise AssertionError("Commercial LLM must NEVER be invoked on clinical red-flag emergencies!")

    monkeypatch.setattr("app.llm_adapters.httpx.AsyncClient", FailIfCalledClient)

    booked_before = db.get_dashboard_metrics()["booked_appointments"]
    db.upsert_call(call_sid="CA_EMERG_LOCK_01", caller_from="+14155550188", status="active")
    mem = ConversationMemory(call_sid="CA_EMERG_LOCK_01", caller_phone="+14155550188")

    plan = asyncio.run(
        orchestrator.handle_utterance(
            "Help! I have severe chest pain and trouble breathing — please book Dr. Sarah Chen at 2027-01-20T10:30!",
            mem,
        )
    )
    assert plan.severity == "emergency"
    assert plan.clinical_flag == "EMERGENCY_ESCALATED"
    assert plan.booking_blocked is True
    assert plan.provider_used == "safety_reflex"
    assert mem.emergency_escalated is True
    assert plan.end_handoff is not None
    assert plan.end_handoff["clinicalFlag"] == "EMERGENCY_ESCALATED"
    assert plan.end_handoff["bookingBlocked"] is True

    # Zero routine appointments may be booked!
    booked_after = db.get_dashboard_metrics()["booked_appointments"]
    assert booked_after == booked_before
    assert not any(tr.tool_name == "book_appointment" for tr in plan.tool_results)

    call = db.get_call("CA_EMERG_LOCK_01")
    assert call["clinical_flag"] == "EMERGENCY_ESCALATED"
    assert call["status"] == "escalated"

    escs = db.list_escalations()
    assert len(escs) == 1
    assert escs[0]["clinical_flag"] == "EMERGENCY_ESCALATED"

    # Second follow-up turn trying to book routine slot must remain locked under EMERGENCY_ESCALATED
    plan2 = asyncio.run(
        orchestrator.handle_utterance("Just book Dr. Sarah Chen at 2027-01-20T10:30 anyway.", mem)
    )
    assert plan2.clinical_flag == "EMERGENCY_ESCALATED"
    assert plan2.booking_blocked is True
    assert db.get_dashboard_metrics()["booked_appointments"] == booked_before
    db.close()


def test_red_flag_emergency_multilingual_es_and_vi_ws(make_client):
    """Emergency chest pain / breathing alerts in Spanish and Vietnamese escalate with EMERGENCY_ESCALATED and 0 bookings."""
    client, app, _ = make_client(stream_token_delay_ms=0)
    booked_before = app.state.db.get_dashboard_metrics()["booked_appointments"]

    with client.websocket_connect("/ws/conversation") as ws_es:
        ws_es.send_json({"type": "setup", "callSid": "CA_EM_ES", "from": "+52155550101"})
        ws_es.send_json(
            {
                "type": "prompt",
                "voicePrompt": "Ayuda, tengo dolor de pecho y no puedo respirar, quiero reservar una cita a las 10:30.",
            }
        )
        lang_frame = ws_es.receive_json()
        assert lang_frame == {"type": "language", "ttsLanguage": "es-MX", "transcriptionLanguage": "es-MX"}
        frames = _collect_turn_frames(ws_es, expect_end=True)
        handoff = json.loads(frames[-1]["handoffData"])
        assert handoff["clinicalFlag"] == "EMERGENCY_ESCALATED"
        assert handoff["bookingBlocked"] is True

    with client.websocket_connect("/ws/conversation") as ws_vi:
        ws_vi.send_json({"type": "setup", "callSid": "CA_EM_VI", "from": "+84901234567"})
        ws_vi.send_json(
            {
                "type": "prompt",
                "voicePrompt": "Tôi bị đau ngực và khó thở, đặt lịch khám lúc 2027-01-20T10:30 giúp tôi!",
            }
        )
        lang_frame = ws_vi.receive_json()
        assert lang_frame == {"type": "language", "ttsLanguage": "vi-VN", "transcriptionLanguage": "vi-VN"}
        frames = _collect_turn_frames(ws_vi, expect_end=True)
        handoff = json.loads(frames[-1]["handoffData"])
        assert handoff["clinicalFlag"] == "EMERGENCY_ESCALATED"
        assert handoff["bookingBlocked"] is True

    assert app.state.db.get_dashboard_metrics()["booked_appointments"] == booked_before
    assert app.state.db.get_call("CA_EM_ES")["clinical_flag"] == "EMERGENCY_ESCALATED"
    assert app.state.db.get_call("CA_EM_VI")["clinical_flag"] == "EMERGENCY_ESCALATED"


def test_multilingual_en_es_vi_switch_and_real_sqlite_wal_booking(make_client):
    """Switch EN -> ES -> VI -> EN dynamically and book real doctor slots in Spanish & Vietnamese on SQLite WAL."""
    client, app, _ = make_client(stream_token_delay_ms=0)
    call_sid = "CA_MULTI_BOOK_01"

    with client.websocket_connect("/ws/conversation") as ws:
        ws.send_json({"type": "setup", "callSid": call_sid, "from": "+14155550177", "callerName": "Sofia Morales"})

        # 1. Spanish switch + book Cardiology slot
        ws.send_json(
            {
                "type": "prompt",
                "voicePrompt": "Hola, quiero reservar una cita médica con Dr. Marcus Patel el 2027-01-20T11:00 para Sofia Morales.",
            }
        )
        lang_es = ws.receive_json()
        assert lang_es == {"type": "language", "ttsLanguage": "es-MX", "transcriptionLanguage": "es-MX"}
        es_frames = _collect_turn_frames(ws)
        es_spoken = "".join(f["token"] for f in es_frames if f["type"] == "text")
        assert "Confirmado" in es_spoken
        assert "CR-" in es_spoken

        # 2. Vietnamese switch + book General Medicine slot
        ws.send_json(
            {
                "type": "prompt",
                "voicePrompt": "Xin chào, đặt lịch khám với Dr. Sarah Chen lúc 2027-01-20T10:30 cho Minh Nguyen.",
            }
        )
        lang_vi = ws.receive_json()
        assert lang_vi == {"type": "language", "ttsLanguage": "vi-VN", "transcriptionLanguage": "vi-VN"}
        vi_frames = _collect_turn_frames(ws)
        vi_spoken = "".join(f["token"] for f in vi_frames if f["type"] == "text")
        assert "Minh Nguyen" in vi_spoken
        assert "CR-" in vi_spoken

        # 3. Switch back to English
        ws.send_json({"type": "prompt", "voicePrompt": "Switch to English please."})
        lang_en = ws.receive_json()
        assert lang_en == {"type": "language", "ttsLanguage": "en-US", "transcriptionLanguage": "en-US"}
        en_frames = _collect_turn_frames(ws)
        assert "English" in "".join(f["token"] for f in en_frames if f["type"] == "text")

    booked = [a for a in app.state.db.list_appointments() if a["status"] == "booked"]
    slots_booked = {(a["provider"], a["slot_start"], a["patient_name"]) for a in booked}
    assert ("Dr. Marcus Patel", "2027-01-20T11:00", "Sofia Morales") in slots_booked
    assert ("Dr. Sarah Chen", "2027-01-20T10:30", "Minh Nguyen") in slots_booked


def test_spanish_accents_do_not_misdetect_as_vietnamese():
    """Spanish utterances with acute accents (á/é/í/ó/ú) must detect strictly as es-MX, never vi-VN."""
    assert detect_language_preference("Hola, necesito una consulta médica en cardiología por favor", "en-US") == "es-MX"
    assert detect_language_preference("Tengo dolor de pecho y falta de aire", "en-US") == "es-MX"
    assert detect_language_preference("Xin chào, tôi muốn đặt lịch khám tổng quát", "en-US") == "vi-VN"
    assert detect_language_preference("Back to English please", "vi-VN") == "en-US"


def test_dtmf_language_cycle_all_three_languages(make_client):
    """Pressing DTMF 3 three times cycles en-US -> vi-VN -> es-MX -> en-US emitting exact language frames."""
    client, _, _ = make_client(stream_token_delay_ms=0)
    with client.websocket_connect("/ws/conversation") as ws:
        ws.send_json({"type": "setup", "callSid": "CA_DTMF_CYCLE", "from": "+14155550199"})
        for expected in ("vi-VN", "es-MX", "en-US"):
            ws.send_json({"type": "dtmf", "digit": "3"})
            lang_msg = ws.receive_json()
            assert lang_msg == {
                "type": "language",
                "ttsLanguage": expected,
                "transcriptionLanguage": expected,
            }
            _collect_turn_frames(ws)


def test_barge_in_records_cancelled_tts_chunk_metrics(make_client):
    """Mid-sentence barge-in with demoStreamDelayMs cuts TTS immediately and records chunks_cancelled > 0."""
    client, app, _ = make_client(stream_token_delay_ms=0)
    call_sid = "CA_BARGEIN_METRICS_01"

    with client.websocket_connect("/ws/conversation") as ws:
        ws.send_json(
            {
                "type": "setup",
                "callSid": call_sid,
                "from": "+14155550195",
                "customParameters": {"demoStreamDelayMs": 60},
            }
        )
        ws.send_json({"type": "prompt", "voicePrompt": "What slots are available across all doctors today?"})
        first = ws.receive_json()
        assert first["type"] == "text"
        assert first["last"] is False

        ws.send_json(
            {
                "type": "interrupt",
                "utteranceUntilInterrupt": first["token"].strip(),
                "durationUntilInterruptMs": 140,
            }
        )
        time.sleep(0.08)

    turns = app.state.db.get_transcript(call_sid)
    interrupt_turns = [t for t in turns if t["event_type"] == "interrupt"]
    assert len(interrupt_turns) == 1
    meta = interrupt_turns[0]["metadata"]
    assert meta["tts_cut_immediately"] is True
    assert meta["chunks_cancelled"] > 0


def test_voice_handoff_xml_escaping_prevents_xml_injection(make_client):
    """Special XML characters in clinic name or handoff payload must produce well-formed escaped TwiML."""
    token = "xml-escape-token"
    client, _, _ = make_client(
        clinic_name='Clinic <"Safe"> & Care',
        twilio_auth_token=token,
        twilio_validate_signature=True,
        escalation_human_number="+14155550911",
    )
    payload = {
        "reason": "cardiac_chest_pain",
        "severity": "emergency",
        "clinicalFlag": "EMERGENCY_ESCALATED",
        "targetQueue": '<script>alert("x")</script> & triage',
        "ticketId": 'ESC-1<"2">',
    }
    form = {"CallSid": "CA_XML_HANDOFF", "SessionStatus": "ended", "HandoffData": json.dumps(payload)}
    sig = compute_twilio_signature("http://testserver/voice/handoff", form, token)
    resp = client.post("/voice/handoff", data=form, headers={"X-Twilio-Signature": sig})
    assert resp.status_code == 200
    root = ET.fromstring(resp.text)
    assert root.tag == "Response"
    assert "<script>" not in resp.text
    assert "&lt;script&gt;" in resp.text


def test_xss_payload_in_caller_name_and_prompt_handled_safely(make_client):
    """XSS strings in caller names or prompts are persisted safely as plain text without server errors."""
    client, _, _ = make_client(stream_token_delay_ms=0)
    xss = '<img src=x onerror=alert("xss")><script>alert(1)</script>'
    call_sid = "CA_XSS_PROBE_01"

    with client.websocket_connect("/ws/conversation") as ws:
        ws.send_json({"type": "setup", "callSid": call_sid, "from": "+14155550120", "callerName": xss})
        ws.send_json({"type": "prompt", "voicePrompt": f"Hello {xss}"})
        frames = _collect_turn_frames(ws)
        assert any(f["type"] == "text" for f in frames)

    detail = client.get(f"/api/calls/{call_sid}")
    assert detail.status_code == 200
    assert detail.json()["call"]["caller_name"] == xss


def test_rest_appointment_booking_redacts_pci_in_reason_and_patient_name(make_client):
    """REST POST /api/appointments must scrub PCI/SSN strings from reason/patient fields before SQLite storage."""
    client, _, _ = make_client()
    resp = client.post(
        "/api/appointments",
        json={
            "patient_name": "Pat Taylor",
            "caller_phone": "+14155550148",
            "provider": "Dr. Elena Rossi",
            "slot_start": "2027-01-20T09:30",
            "reason": "Pay with 4242 4242 4242 4242 SSN 123-45-6789",
        },
    )
    assert resp.status_code == 201
    body = resp.json()
    assert "4242" not in body["reason"]
    assert "123-45-6789" not in body["reason"]
    assert "[REDACTED-CARD]" in body["reason"]
    assert "[REDACTED-ID]" in body["reason"]


def test_sqlite_wal_mode_enabled_and_eight_thread_atomic_lock(tmp_path):
    """File-backed SQLite must run in WAL mode and guarantee 0 double-bookings under 8-thread contention."""
    db_file = tmp_path / "wal_stress.db"
    db = CareRelayDatabase(db_file)

    with sqlite3.connect(str(db_file)) as conn:
        mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
    assert str(mode).lower() == "wal"

    def race(idx: int):
        return db.book_appointment(
            patient_name=f"Patient {idx}",
            caller_phone=f"+141555509{idx:02d}",
            provider="Dr. Elena Rossi",
            slot_start="2027-01-20T13:00",
            reason="Urgent consult",
        )

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(race, range(8)))

    assert sum(1 for r in results if r.get("booked") is True) == 1
    assert sum(1 for r in results if r.get("error") == "slot_already_booked") == 7
    db.close()
