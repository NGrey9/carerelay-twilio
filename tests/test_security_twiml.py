"""Tests for Twilio X-Twilio-Signature HMAC-SHA1 verification and ConversationRelay TwiML XML."""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET

import pytest
from starlette.websockets import WebSocketDisconnect

from app.security import compute_twilio_signature, validate_twilio_signature


def test_twilio_signature_official_reference_vector():
    """Verify HMAC-SHA1 matches Twilio's official docs RequestValidator vector byte-for-byte."""
    # Official reference vector from Twilio Webhook Security docs:
    # https://www.twilio.com/docs/usage/webhooks/webhooks-security
    url = "https://mycompany.com/myapp.php?foo=1&bar=2"
    params = {
        "CallSid": "CA1234567890ABCDE",
        "Caller": "+14158675309",
        "Digits": "1234",
        "From": "+14158675309",
        "To": "+18005551212",
    }
    auth_token = "12345"
    expected_sig = "RSOYDt4T1cUTdK1PDd93/VVr8B8="
    sig = compute_twilio_signature(url, params, auth_token)
    assert sig == expected_sig
    assert validate_twilio_signature(url, params, sig, auth_token) is True
    assert validate_twilio_signature(url, params, sig + "x", auth_token) is False
    # Verify parameter ordering invariance
    shuffled = {k: params[k] for k in reversed(list(params.keys()))}
    assert compute_twilio_signature(url, shuffled, auth_token) == expected_sig


def test_inbound_signature_with_reverse_proxy_headers(make_client):
    """Ensure ngrok/Fly.io reverse-proxy headers reconstruct exact public HTTPS URL for signing."""
    token = "proxy-secret-token"
    client, _, _ = make_client(
        twilio_auth_token=token,
        twilio_validate_signature=True,
        public_base_url="https://carerelay.ngrok-free.app",
    )
    form_params = {"CallSid": "CA_PROXY_01", "From": "+14155550111", "To": "+18005550199"}
    public_url = "https://carerelay.ngrok-free.app/voice/inbound"
    sig = compute_twilio_signature(public_url, form_params, token)

    resp = client.post(
        "/voice/inbound",
        data=form_params,
        headers={
            "X-Twilio-Signature": sig,
            "X-Forwarded-Proto": "https",
            "X-Forwarded-Host": "carerelay.ngrok-free.app",
        },
    )
    assert resp.status_code == 200
    assert "wss://carerelay.ngrok-free.app/ws/conversation" in resp.text


def test_inbound_auto_detects_forwarded_host_when_public_base_url_empty(make_client):
    """When PUBLIC_BASE_URL is empty, TwiML must use X-Forwarded-Proto & X-Forwarded-Host instead of localhost."""
    client, _, _ = make_client(
        public_base_url="",
        twilio_validate_signature=False,
    )
    resp = client.post(
        "/voice/inbound",
        data={"CallSid": "CA_FWD_01", "From": "+14155550111"},
        headers={
            "X-Forwarded-Proto": "https",
            "X-Forwarded-Host": "demo.ngrok-free.app",
        },
    )
    assert resp.status_code == 200
    root = ET.fromstring(resp.text)
    connect = root.find("Connect")
    relay = connect.find("ConversationRelay")
    assert connect.attrib["action"] == "https://demo.ngrok-free.app/voice/handoff"
    assert relay.attrib["url"] == "wss://demo.ngrok-free.app/ws/conversation"


def test_inbound_twiml_escapes_double_quotes_in_attributes(make_client):
    """Clinic names with quotes and ampersands must still produce valid XML attributes."""
    client, _, _ = make_client(
        clinic_name='Harbor "Bay" & Health Clinic',
        public_base_url="https://demo.carerelay.app",
    )
    resp = client.post("/voice/inbound", data={"CallSid": "CA_XML_ESC"})
    assert resp.status_code == 200
    root = ET.fromstring(resp.text)
    relay = root.find("Connect").find("ConversationRelay")
    assert 'Harbor "Bay" & Health Clinic' in relay.attrib["welcomeGreeting"]
    params_tags = {p.attrib["name"]: p.attrib["value"] for p in relay.findall("Parameter")}
    assert params_tags["clinic"] == 'Harbor "Bay" & Health Clinic'


def test_inbound_twiml_xml_and_signature_enforcement(make_client):
    token = "super-secret-twilio-token"
    client, _, _ = make_client(
        twilio_auth_token=token,
        twilio_validate_signature=True,
        public_base_url="https://demo.carerelay.app",
    )

    form_params = {
        "CallSid": "CA_INBOUND_001",
        "From": "+14155550111",
        "To": "+18005550199",
    }

    # 1. Missing signature must be rejected with 403
    resp_missing = client.post("/voice/inbound", data=form_params)
    assert resp_missing.status_code == 403

    # 2. Tampered signature must be rejected with 403
    resp_bad = client.post(
        "/voice/inbound",
        data=form_params,
        headers={"X-Twilio-Signature": "invalid-signature"},
    )
    assert resp_bad.status_code == 403

    # 3. Valid HMAC-SHA1 signature succeeds and returns valid ConversationRelay TwiML XML
    signed_url = "http://testserver/voice/inbound"
    valid_sig = compute_twilio_signature(signed_url, form_params, token)
    resp_ok = client.post(
        "/voice/inbound",
        data=form_params,
        headers={"X-Twilio-Signature": valid_sig},
    )
    assert resp_ok.status_code == 200
    assert "application/xml" in resp_ok.headers["content-type"]

    root = ET.fromstring(resp_ok.text)
    assert root.tag == "Response"
    connect = root.find("Connect")
    assert connect is not None
    assert connect.attrib["action"] == "https://demo.carerelay.app/voice/handoff"
    assert connect.attrib["method"] == "POST"

    relay = connect.find("ConversationRelay")
    assert relay is not None
    assert relay.attrib["url"] == "wss://demo.carerelay.app/ws/conversation"
    assert relay.attrib["dtmfDetection"] == "true"
    assert relay.attrib["interruptible"] == "any"
    assert relay.attrib["welcomeGreetingInterruptible"] == "any"
    assert "Harbor Health Clinic" in relay.attrib["welcomeGreeting"]

    params_tags = {p.attrib["name"]: p.attrib["value"] for p in relay.findall("Parameter")}
    assert params_tags["clinic"] == "Harbor Health Clinic"
    assert params_tags["language"] == "en-US"


def test_websocket_signature_enforcement(make_client):
    token = "ws-secret-token"
    client, _, _ = make_client(
        twilio_auth_token=token,
        twilio_validate_signature=True,
    )

    # Reject WebSocket without valid X-Twilio-Signature
    with pytest.raises(WebSocketDisconnect) as exc_info:
        with client.websocket_connect("/ws/conversation") as ws:
            ws.receive_text()
    assert exc_info.value.code == 1008

    # Accept WebSocket with valid signature matching ws://testserver/ws/conversation
    sig = compute_twilio_signature("ws://testserver/ws/conversation", None, token)
    with client.websocket_connect(
        "/ws/conversation",
        headers={"X-Twilio-Signature": sig},
    ) as ws:
        ws.send_json({"type": "setup", "callSid": "CA_WS_SIG_OK", "from": "+14155550123"})
        ws.send_json({"type": "prompt", "voicePrompt": "Hello"})
        msg = ws.receive_json()
        assert msg["type"] == "text"


def test_voice_handoff_callback_routing(make_client):
    token = "handoff-token"
    client, app, _ = make_client(
        twilio_auth_token=token,
        twilio_validate_signature=True,
        escalation_human_number="+14155550911",
    )
    app.state.db.upsert_call(call_sid="CA_HANDOFF_1", caller_from="+14155550188", status="active")

    handoff_payload = {
        "reason": "cardiac_chest_pain",
        "severity": "emergency",
        "targetQueue": "emergency_triage_nurse",
        "ticketId": "ESC-9911",
        "summary": "Severe chest pain reported.",
    }
    form_params = {
        "CallSid": "CA_HANDOFF_1",
        "SessionStatus": "ended",
        "HandoffData": json.dumps(handoff_payload),
    }
    sig = compute_twilio_signature("http://testserver/voice/handoff", form_params, token)
    resp = client.post("/voice/handoff", data=form_params, headers={"X-Twilio-Signature": sig})
    assert resp.status_code == 200

    root = ET.fromstring(resp.text)
    assert root.tag == "Response"
    dial = root.find("Dial")
    assert dial is not None
    assert dial.text == "+14155550911"

    call = app.state.db.get_call("CA_HANDOFF_1")
    assert call["status"] == "escalated"
    assert "ESC-9911" in (call["handoff_data"] or "")
