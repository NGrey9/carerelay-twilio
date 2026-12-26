"""End-to-end tests for Twilio ConversationRelay WebSocket protocol lifecycle."""

from __future__ import annotations

import json
import time


def _collect_turn_frames(ws, *, expect_end: bool = False):
    """Read WebSocket frames until a `text` frame with last=True (plus trailing sendDigits/end)."""
    frames = []
    while True:
        msg = ws.receive_json()
        frames.append(msg)
        if expect_end and msg["type"] == "end":
            break
        if not expect_end and msg["type"] == "text" and msg.get("last") is True:
            break
    return frames


def test_full_conversation_relay_lifecycle_booking_interrupt_dtmf_escalation_end(make_client):
    """Covers setup -> prompt -> SQLite booking -> conflict -> interrupt -> dtmf -> sendDigits -> error -> emergency -> end."""
    client, app, _ = make_client(stream_token_delay_ms=0)
    call_sid = "CA_E2E_LIFECYCLE_01"

    with client.websocket_connect("/ws/conversation") as ws:
        # 1. setup
        ws.send_json(
            {
                "type": "setup",
                "sessionId": "VX_E2E_01",
                "accountSid": "AC_TEST",
                "callSid": call_sid,
                "from": "+14155550155",
                "to": "+18005550100",
                "callerName": "Maya Lin",
                "customParameters": {"clinic": "Harbor Health Clinic", "language": "en-US"},
            }
        )

        # 2. prompt -> book Dr. Sarah Chen at 2027-01-20T10:30
        ws.send_json(
            {
                "type": "prompt",
                "voicePrompt": "Please book an appointment with Dr. Sarah Chen at 2027-01-20T10:30 for Maya Lin.",
                "lang": "en-US",
                "last": True,
            }
        )
        book_frames = _collect_turn_frames(ws)
        spoken_book = "".join(f["token"] for f in book_frames if f["type"] == "text")
        assert "Confirmed" in spoken_book
        assert "CR-" in spoken_book

        # Confirm SQLite persisted booking + SMS outbox entry
        booked_rows = [
            a for a in app.state.db.list_appointments() if a["slot_start"] == "2027-01-20T10:30" and a["status"] == "booked"
        ]
        assert len(booked_rows) == 1
        assert booked_rows[0]["patient_name"] == "Maya Lin"
        assert len(app.state.db.list_sms()) >= 1

        # 3. Attempt double-booking the exact same slot -> gracefully refused
        ws.send_json(
            {
                "type": "prompt",
                "voicePrompt": "Book Dr. Sarah Chen at 2027-01-20T10:30 for Sam Carter.",
                "lang": "en-US",
                "last": True,
            }
        )
        conflict_frames = _collect_turn_frames(ws)
        spoken_conflict = "".join(f["token"] for f in conflict_frames if f["type"] == "text")
        assert "already booked" in spoken_conflict.lower()

        # 4. interrupt (barge-in)
        ws.send_json(
            {
                "type": "interrupt",
                "utteranceUntilInterrupt": "That slot is already booked",
                "durationUntilInterruptMs": 410,
            }
        )

        # 5. dtmf digit "2" -> prescription lookup RX-4091
        ws.send_json({"type": "dtmf", "digit": "2"})
        dtmf2_frames = _collect_turn_frames(ws)
        spoken_rx = "".join(f["token"] for f in dtmf2_frames if f["type"] == "text")
        assert "RX-4091" in spoken_rx
        assert "Ready for pickup" in spoken_rx

        # 6. dtmf digit "#" -> sends text + OutgoingSendDigits (`sendDigits`)
        ws.send_json({"type": "dtmf", "digit": "#"})
        dtmf_hash_frames = _collect_turn_frames(ws)
        send_digits_msg = ws.receive_json()
        assert send_digits_msg["type"] == "sendDigits"
        assert send_digits_msg["digits"] == "2w401#"
        assert any(f["type"] == "text" for f in dtmf_hash_frames)

        # 7. dtmf digit "3" -> language switch emitting `language` frame to vi-VN
        ws.send_json({"type": "dtmf", "digit": "3"})
        lang_frame = ws.receive_json()
        assert lang_frame == {
            "type": "language",
            "ttsLanguage": "vi-VN",
            "transcriptionLanguage": "vi-VN",
        }
        vi_frames = _collect_turn_frames(ws)
        spoken_vi = "".join(f["token"] for f in vi_frames if f["type"] == "text")
        assert "tiếng Việt" in spoken_vi

        # 8. error event -> recovers gracefully without closing socket
        ws.send_json({"type": "error", "description": "Temporary TTS jitter", "code": 64111})
        err_recovery = ws.receive_json()
        assert err_recovery["type"] == "text"
        assert err_recovery["last"] is True

        # 9. Emergency escalation with PCI number -> scrubs card + emits `end` with structured `handoffData`
        ws.send_json(
            {
                "type": "prompt",
                "voicePrompt": "Cấp cứu! Tôi bị đau ngực dữ dội và khó thở, thẻ 4111 2222 3333 4444!",
                "lang": "vi-VN",
                "last": True,
            }
        )
        em_frames = _collect_turn_frames(ws, expect_end=True)
        end_frame = em_frames[-1]
        assert end_frame["type"] == "end"
        handoff = json.loads(end_frame["handoffData"])
        assert handoff["severity"] == "emergency"
        assert handoff["targetQueue"] == "emergency_triage_nurse"
        assert handoff["pciSanitized"] is True
        assert "4111" not in end_frame["handoffData"]
        assert "[REDACTED-CARD]" in handoff["summary"]

    # Verify persisted call telemetry & escalation record in SQLite
    call = app.state.db.get_call(call_sid)
    assert call is not None
    assert call["status"] == "escalated"
    assert call["severity"] == "emergency"
    assert call["interrupt_count"] == 1
    assert call["language"] == "vi-VN"

    escalations = app.state.db.list_escalations()
    assert len(escalations) == 1
    assert escalations[0]["call_sid"] == call_sid


def test_async_barge_in_cancels_mid_stream_response(make_client):
    """When stream_token_delay_ms > 0, an incoming `interrupt` cancels remaining tokens in flight."""
    client, app, _ = make_client(stream_token_delay_ms=45)
    call_sid = "CA_BARGEIN_ASYNC_01"

    with client.websocket_connect("/ws/conversation") as ws:
        ws.send_json({"type": "setup", "callSid": call_sid, "from": "+14155550190"})
        ws.send_json({"type": "prompt", "voicePrompt": "What slots are available?"})

        # Receive just the first streamed chunk (last should be False for multi-word response)
        first_chunk = ws.receive_json()
        assert first_chunk["type"] == "text"
        assert first_chunk["last"] is False

        # Immediately barge in!
        ws.send_json(
            {
                "type": "interrupt",
                "utteranceUntilInterrupt": first_chunk["token"].strip(),
                "durationMs": 120,
            }
        )
        time.sleep(0.05)

        # Follow up immediately with a short prescription lookup; confirm clean turnaround
        ws.send_json({"type": "prompt", "voicePrompt": "Actually just check RX-4091."})
        collected = []
        for _ in range(40):
            frame = ws.receive_json()
            collected.append(frame)
            if frame["type"] == "text" and frame.get("last") is True and "RX-4091" in "".join(
                f.get("token", "") for f in collected
            ):
                break
        combined = "".join(f.get("token", "") for f in collected)
        assert "RX-4091" in combined

    call = app.state.db.get_call(call_sid)
    assert call["interrupt_count"] == 1
    turns = app.state.db.get_transcript(call_sid)
    assert any(t["event_type"] == "interrupt" for t in turns)


def test_voice_book_reschedule_cancel_and_goodbye_end(make_client):
    """Voice-driven full appointment CRUD plus clean goodbye session termination."""
    client, app, _ = make_client(stream_token_delay_ms=0)
    call_sid = "CA_CRUD_VOICE_01"

    with client.websocket_connect("/ws/conversation") as ws:
        ws.send_json({"type": "setup", "callSid": call_sid, "from": "+14155550166", "callerName": "Liam Chen"})

        # Book
        ws.send_json({"type": "prompt", "voicePrompt": "Book Dr. Sarah Chen at 2027-01-20T10:30 for Liam Chen."})
        frames = _collect_turn_frames(ws)
        text = "".join(f["token"] for f in frames if f["type"] == "text")
        assert "Confirmed" in text

        # Reschedule using session-remembered confirmation code
        ws.send_json({"type": "prompt", "voicePrompt": "Please reschedule my appointment to 2027-01-20T14:00."})
        frames = _collect_turn_frames(ws)
        text = "".join(f["token"] for f in frames if f["type"] == "text")
        assert "moved booking" in text.lower()

        # Cancel using session-remembered confirmation code
        ws.send_json({"type": "prompt", "voicePrompt": "Actually cancel my appointment please."})
        frames = _collect_turn_frames(ws)
        text = "".join(f["token"] for f in frames if f["type"] == "text")
        assert "cancelled appointment" in text.lower()

        # Goodbye -> clean `end` frame
        ws.send_json({"type": "prompt", "voicePrompt": "That's all, goodbye!"})
        end_frames = _collect_turn_frames(ws, expect_end=True)
        assert end_frames[-1]["type"] == "end"
        handoff = json.loads(end_frames[-1]["handoffData"])
        assert handoff["reason"] == "caller_completed_conversation"

    call = app.state.db.get_call(call_sid)
    assert call["status"] == "completed"


def test_multilingual_auto_detection_vietnamese_and_spanish(make_client):
    """Verify natural speech in Vietnamese and Spanish automatically emits `language` frames."""
    client, app, _ = make_client(stream_token_delay_ms=0)
    call_sid = "CA_MULTILANG_01"

    with client.websocket_connect("/ws/conversation") as ws:
        ws.send_json({"type": "setup", "callSid": call_sid, "from": "+84901234567"})

        # Speak Vietnamese -> auto switch to vi-VN and check RX-5512
        ws.send_json({"type": "prompt", "voicePrompt": "Xin chào, kiểm tra giúp tôi đơn thuốc RX-5512."})
        lang_vi = ws.receive_json()
        assert lang_vi == {"type": "language", "ttsLanguage": "vi-VN", "transcriptionLanguage": "vi-VN"}
        vi_frames = _collect_turn_frames(ws)
        vi_text = "".join(f["token"] for f in vi_frames if f["type"] == "text")
        assert "RX-5512" in vi_text
        assert "Minh Nguyen" in vi_text

        # Speak Spanish -> auto switch to es-MX
        ws.send_json({"type": "prompt", "voicePrompt": "Hola, quiero consultar mi receta RX-4091 en español."})
        lang_es = ws.receive_json()
        assert lang_es == {"type": "language", "ttsLanguage": "es-MX", "transcriptionLanguage": "es-MX"}
        es_frames = _collect_turn_frames(ws)
        es_text = "".join(f["token"] for f in es_frames if f["type"] == "text")
        assert "RX-4091" in es_text

    assert app.state.db.get_call(call_sid)["language"] == "es-MX"


def test_dtmf_emergency_digit_9_and_operator_digit_0(make_client):
    """Verify DTMF 9 triggers emergency escalation end-handoff and DTMF 0 triggers live agent handoff."""
    client, app, _ = make_client(stream_token_delay_ms=0)

    with client.websocket_connect("/ws/conversation") as ws9:
        ws9.send_json({"type": "setup", "callSid": "CA_DTMF_9", "from": "+14155550191"})
        ws9.send_json({"type": "dtmf", "digit": "9"})
        frames9 = _collect_turn_frames(ws9, expect_end=True)
        handoff9 = json.loads(frames9[-1]["handoffData"])
        assert handoff9["severity"] == "emergency"
        assert handoff9["targetQueue"] == "emergency_triage_nurse"

    with client.websocket_connect("/ws/conversation") as ws0:
        ws0.send_json({"type": "setup", "callSid": "CA_DTMF_0", "from": "+14155550192"})
        ws0.send_json({"type": "dtmf", "digit": "0"})
        frames0 = _collect_turn_frames(ws0, expect_end=True)
        handoff0 = json.loads(frames0[-1]["handoffData"])
        assert handoff0["severity"] == "urgent"
        assert handoff0["targetQueue"] == "clinic_care_team"

    assert app.state.db.get_call("CA_DTMF_9")["status"] == "escalated"
    assert app.state.db.get_call("CA_DTMF_0")["status"] == "escalated"
