"""Tests for Live Operator Dashboard telemetry WS, REST APIs, outbound trigger, and UI."""

from __future__ import annotations


def test_health_and_dashboard_static_ui(make_client):
    client, _, _ = make_client()

    health = client.get("/health")
    assert health.status_code == 200
    body = health.json()
    assert body["status"] == "ok"
    assert body["llm_provider"] == "local"

    index = client.get("/")
    assert index.status_code == 200
    assert "CareRelay" in index.text
    assert "Interactive Call Simulator" in index.text


def test_dashboard_websocket_receives_live_call_telemetry(make_client):
    client, _, _ = make_client(stream_token_delay_ms=0)

    with client.websocket_connect("/ws/dashboard") as dash_ws:
        snapshot_msg = dash_ws.receive_json()
        assert snapshot_msg["type"] == "state_snapshot"
        assert "metrics" in snapshot_msg["data"]
        assert len(snapshot_msg["data"]["open_slots"]) >= 8

        # Run a live conversation call while dashboard is connected
        with client.websocket_connect("/ws/conversation") as call_ws:
            call_ws.send_json(
                {
                    "type": "setup",
                    "callSid": "CA_DASH_LIVE_01",
                    "from": "+14155550133",
                    "callerName": "Elena Park",
                }
            )
            call_ws.send_json(
                {
                    "type": "prompt",
                    "voicePrompt": "I have chest pain and cannot breathe!",
                }
            )
            while True:
                frame = call_ws.receive_json()
                if frame["type"] == "end":
                    break

        # Drain dashboard events and verify real-time push notifications arrived
        received_types = set()
        for _ in range(12):
            dash_ws.send_text("ping")
            evt = dash_ws.receive_json()
            received_types.add(evt["type"])
            if evt["type"] == "pong":
                break

        assert "call_started" in received_types
        assert "transcript_turn" in received_types
        assert "tool_call" in received_types
        assert "escalation_alert" in received_types
        assert "call_ended" in received_types

    # Verify REST call detail API matches
    detail = client.get("/api/calls/CA_DASH_LIVE_01")
    assert detail.status_code == 200
    detail_json = detail.json()
    assert detail_json["call"]["severity"] == "emergency"
    assert len(detail_json["transcript"]) >= 3
    assert len(detail_json["tool_calls"]) >= 1


def test_appointments_rest_api_and_outbound_trigger(make_client):
    client, _, _ = make_client()

    # 1. Book open slot via REST API -> 201 Created
    resp1 = client.post(
        "/api/appointments",
        json={
            "patient_name": "Chris Evans",
            "caller_phone": "+14155550144",
            "provider": "Dr. Marcus Patel",
            "slot_start": "2027-01-20T11:00",
            "reason": "Cardiology consult",
        },
    )
    assert resp1.status_code == 201
    code = resp1.json()["confirmation_code"]

    # 2. Double-book exact same slot -> 409 Conflict
    resp2 = client.post(
        "/api/appointments",
        json={
            "patient_name": "Second Caller",
            "caller_phone": "+14155550145",
            "provider": "Dr. Marcus Patel",
            "slot_start": "2027-01-20T11:00",
        },
    )
    assert resp2.status_code == 409
    assert resp2.json()["error"] == "slot_already_booked"

    # 3. Cancel appointment via DELETE
    resp_del = client.delete(f"/api/appointments/{code}")
    assert resp_del.status_code == 200
    assert resp_del.json()["cancelled"] is True

    # 4. Outbound call trigger endpoint (simulated local mode without Twilio creds)
    outbound = client.post(
        "/api/calls/outbound",
        json={
            "to_number": "+14155550199",
            "caller_name": "Devpost Judge",
            "language": "en-US",
        },
    )
    assert outbound.status_code == 200
    out_json = outbound.json()
    assert out_json["mode"] == "simulated_local"
    assert out_json["call_sid"].startswith("CA_OUT_")
    assert "/voice/inbound" in out_json["twiml_url"]

    # 5. Demo reset clears transient calls and restores pristine seeded schedule
    reset = client.post("/api/demo/reset")
    assert reset.status_code == 200
    assert reset.json()["status"] == "reset"
    assert reset.json()["metrics"]["total_calls"] == 0
    assert reset.json()["metrics"]["booked_appointments"] == 1
