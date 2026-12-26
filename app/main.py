"""FastAPI application entrypoint for CareRelay Voice AI on Twilio ConversationRelay."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

from fastapi import FastAPI, HTTPException, Request, Response, WebSocket
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.config import Settings, get_settings
from app.database import CareRelayDatabase, utc_now_iso
from app.llm_adapters import DualBrainAgentOrchestrator
from app.models import BookAppointmentRequest, OutboundCallRequest
from app.security import reconstruct_external_url, validate_twilio_signature
from app.session import ConversationRelaySession
from app.telemetry import DashboardHub
from app.tools import CareRelayToolExecutor
from app.triage import redact_pci
from app.twilio_client import TwilioRestClient

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"

STRICT_CSP = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self'; "
    "img-src 'self' data:; "
    "font-src 'self'; "
    "connect-src 'self' ws: wss:; "
    "object-src 'none'; "
    "base-uri 'self'; "
    "frame-ancestors 'none'; "
    "form-action 'self'"
)


def _xml_attr(value: str) -> str:
    """Escape XML attribute values safely, including double quotes."""
    return escape(value, {'"': "&quot;"})


def build_inbound_twiml(
    *,
    ws_url: str,
    handoff_url: str,
    settings: Settings,
    caller_language: str | None = None,
) -> str:
    """Build Twilio ConversationRelay TwiML XML document."""
    lang = caller_language or settings.twilio_default_language
    greeting = _xml_attr(
        f"Hello, thank you for calling {settings.clinic_name}. "
        "I am CareRelay, your multilingual voice assistant. "
        "You can ask to book or reschedule an appointment, check a prescription or order, "
        "switch to Vietnamese or Spanish, or press 9 for emergency nurse triage. How can I help you today?"
    )
    clinic_param = _xml_attr(settings.clinic_name)
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        "<Response>\n"
        f'  <Connect action="{_xml_attr(handoff_url)}" method="POST">\n'
        f'    <ConversationRelay\n'
        f'      url="{_xml_attr(ws_url)}"\n'
        f'      welcomeGreeting="{greeting}"\n'
        f'      welcomeGreetingInterruptible="any"\n'
        f'      interruptible="any"\n'
        f'      dtmfDetection="true"\n'
        f'      transcriptionProvider="{_xml_attr(settings.twilio_transcription_provider)}"\n'
        f'      ttsProvider="{_xml_attr(settings.twilio_tts_provider)}"\n'
        f'      voice="{_xml_attr(settings.twilio_tts_voice)}"\n'
        f'      language="{_xml_attr(lang)}"\n'
        f'      speechTimeout="{_xml_attr(settings.twilio_speech_timeout)}">\n'
        f'      <Parameter name="clinic" value="{clinic_param}" />\n'
        f'      <Parameter name="language" value="{_xml_attr(lang)}" />\n'
        "    </ConversationRelay>\n"
        "  </Connect>\n"
        "</Response>"
    )


def build_handoff_twiml(
    *,
    handoff_data: dict[str, Any] | None,
    escalation_number: str,
    clinic_name: str,
) -> str:
    """Build TwiML response for Twilio's `<Connect action='/voice/handoff'>` callback."""
    if not handoff_data:
        return (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            "<Response>\n"
            f"  <Say>Thank you for calling {escape(clinic_name)}. Goodbye.</Say>\n"
            "  <Hangup />\n"
            "</Response>"
        )

    severity = str(handoff_data.get("severity") or "routine")
    reason = str(handoff_data.get("reason") or "")
    ticket_id = str(handoff_data.get("ticketId") or "")
    if severity in ("urgent", "emergency") or "transfer" in reason:
        if escalation_number:
            say_msg = (
                f"Connecting you now to our {escape(handoff_data.get('targetQueue', 'care team'))} "
                f"with reference {escape(ticket_id)}."
            )
            return (
                '<?xml version="1.0" encoding="UTF-8"?>\n'
                "<Response>\n"
                f"  <Say>{say_msg}</Say>\n"
                f"  <Dial>{escape(escalation_number)}</Dial>\n"
                "</Response>"
            )
        say_msg = (
            f"Your priority triage ticket {escape(ticket_id)} is logged on our live operator desk. "
            "An on-call nurse has received your summary and will follow up immediately."
        )
        return (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            "<Response>\n"
            f"  <Say>{say_msg}</Say>\n"
            "  <Hangup />\n"
            "</Response>"
        )

    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        "<Response>\n"
        f"  <Say>Thank you for calling {escape(clinic_name)}. Goodbye.</Say>\n"
        "  <Hangup />\n"
        "</Response>"
    )


def create_app(custom_settings: Settings | None = None) -> FastAPI:
    """Application factory so tests can inject isolated SQLite DB & settings cleanly."""
    settings = custom_settings or get_settings()
    db = CareRelayDatabase(settings.resolved_db_path())
    twilio_client = TwilioRestClient(settings, db)
    tools = CareRelayToolExecutor(db, twilio_client)
    orchestrator = DualBrainAgentOrchestrator(settings, tools)
    hub = DashboardHub()

    app = FastAPI(
        title=settings.app_name,
        version="1.1.0",
        description="CareRelay — Multilingual Voice AI Receptionist & Emergency Triage Agent on Twilio ConversationRelay",
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.middleware("http")
    async def attach_security_headers(request: Request, call_next: Any) -> Response:
        response: Response = await call_next(request)
        response.headers["Content-Security-Policy"] = STRICT_CSP
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Permissions-Policy"] = "geolocation=(), camera=()"
        return response

    app.state.settings = settings
    app.state.db = db
    app.state.twilio_client = twilio_client
    app.state.tools = tools
    app.state.orchestrator = orchestrator
    app.state.hub = hub

    if STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    async def _verify_http_twilio_signature(request: Request, form_params: dict[str, str]) -> None:
        if not settings.twilio_validate_signature:
            return
        signature = request.headers.get("X-Twilio-Signature")
        external_url = reconstruct_external_url(str(request.url), request.headers, websocket=False)
        if not validate_twilio_signature(
            url=external_url,
            params=form_params,
            signature=signature,
            auth_token=settings.twilio_auth_token,
        ):
            raise HTTPException(status_code=403, detail="Invalid X-Twilio-Signature")

    # =========================================================================
    # UI & Health
    # =========================================================================

    @app.get("/", include_in_schema=False)
    async def serve_dashboard() -> FileResponse:
        return FileResponse(str(STATIC_DIR / "index.html"))

    @app.get("/health")
    async def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "app_name": settings.app_name,
            "clinic_name": settings.clinic_name,
            "llm_provider": settings.resolved_llm_provider(),
            "twilio_live_configured": twilio_client.is_live_configured,
            "signature_validation_enabled": settings.twilio_validate_signature,
            "dashboard_clients": hub.client_count,
            "metrics": db.get_dashboard_metrics(),
        }

    # =========================================================================
    # Twilio Voice Webhooks (TwiML)
    # =========================================================================

    @app.post("/voice/inbound")
    async def voice_inbound(request: Request) -> Response:
        form_data = await request.form()
        params = {str(k): str(v) for k, v in form_data.items()}
        await _verify_http_twilio_signature(request, params)

        req_base = reconstruct_external_url(str(request.base_url).rstrip("/"), request.headers, websocket=False)
        ws_url = settings.resolved_ws_url(req_base)
        handoff_url = settings.resolved_http_url("/voice/handoff", req_base)
        lang = request.query_params.get("lang") or settings.twilio_default_language

        call_sid = params.get("CallSid")
        if call_sid:
            db.upsert_call(
                call_sid=call_sid,
                caller_from=params.get("From", ""),
                caller_to=params.get("To", settings.twilio_phone_number),
                language=lang,
                status="connecting",
                llm_provider=settings.resolved_llm_provider(),
            )

        twiml = build_inbound_twiml(
            ws_url=ws_url,
            handoff_url=handoff_url,
            settings=settings,
            caller_language=lang,
        )
        return Response(content=twiml, media_type="application/xml")

    @app.post("/voice/handoff")
    async def voice_handoff(request: Request) -> Response:
        form_data = await request.form()
        params = {str(k): str(v) for k, v in form_data.items()}
        await _verify_http_twilio_signature(request, params)

        call_sid = params.get("CallSid", "")
        session_status = params.get("SessionStatus", "ended")
        handoff_raw = params.get("HandoffData", "")

        handoff_parsed: dict[str, Any] | None = None
        if handoff_raw:
            try:
                handoff_parsed = json.loads(handoff_raw)
            except json.JSONDecodeError:
                handoff_parsed = {"reason": "raw_handoff", "summary": handoff_raw}

        if call_sid:
            new_status = (
                "escalated"
                if handoff_parsed and handoff_parsed.get("severity") in ("urgent", "emergency")
                else "completed"
            )
            c_flag = ""
            if handoff_parsed:
                c_flag = str(handoff_parsed.get("clinicalFlag") or "")
                if not c_flag and handoff_parsed.get("severity") == "emergency":
                    c_flag = "EMERGENCY_ESCALATED"
            updated = db.update_call(
                call_sid,
                status=new_status,
                clinical_flag=c_flag or None,
                handoff_data=handoff_raw or None,
                ended_at=utc_now_iso(),
            )
            turn = db.add_transcript_turn(
                call_sid=call_sid,
                role="system",
                event_type="handoff_callback",
                content=f"Twilio <Connect action> received (SessionStatus={session_status})",
                metadata={"sessionStatus": session_status, "handoffData": handoff_parsed},
            )
            await hub.broadcast(
                "handoff_callback",
                {
                    "call": updated,
                    "turn": turn,
                    "handoffData": handoff_parsed,
                    "metrics": db.get_dashboard_metrics(),
                },
            )

        twiml = build_handoff_twiml(
            handoff_data=handoff_parsed,
            escalation_number=settings.escalation_human_number,
            clinic_name=settings.clinic_name,
        )
        return Response(content=twiml, media_type="application/xml")

    # =========================================================================
    # Twilio ConversationRelay WebSocket + Live Operator Dashboard WebSocket
    # =========================================================================

    @app.websocket("/ws/conversation")
    async def ws_conversation(websocket: WebSocket) -> None:
        if settings.twilio_validate_signature:
            sig = websocket.headers.get("x-twilio-signature")
            ws_url = reconstruct_external_url(str(websocket.url), websocket.headers, websocket=True)
            if not validate_twilio_signature(
                url=ws_url,
                params=None,
                signature=sig,
                auth_token=settings.twilio_auth_token,
            ):
                await websocket.close(code=1008, reason="Invalid X-Twilio-Signature")
                return

        await websocket.accept()
        session = ConversationRelaySession(
            websocket=websocket,
            settings=settings,
            db=db,
            tools=tools,
            orchestrator=orchestrator,
            hub=hub,
        )
        await session.run()

    @app.websocket("/ws/dashboard")
    async def ws_dashboard(websocket: WebSocket) -> None:
        await hub.connect(websocket)
        try:
            await websocket.send_json({"type": "state_snapshot", "data": _build_snapshot()})
            while True:
                msg = await websocket.receive_text()
                if msg == "ping":
                    await websocket.send_json({"type": "pong"})
                elif msg == "refresh":
                    await websocket.send_json({"type": "state_snapshot", "data": _build_snapshot()})
        except Exception:
            pass
        finally:
            await hub.disconnect(websocket)

    # =========================================================================
    # Dashboard Telemetry & Judge Outbound-Call REST APIs
    # =========================================================================

    def _build_snapshot() -> dict[str, Any]:
        return {
            "app_name": settings.app_name,
            "clinic_name": settings.clinic_name,
            "llm_provider": settings.resolved_llm_provider(),
            "twilio_live_configured": twilio_client.is_live_configured,
            "metrics": db.get_dashboard_metrics(),
            "calls": db.list_calls(limit=30),
            "appointments": db.list_appointments(include_cancelled=True),
            "open_slots": db.list_available_slots(),
            "orders": db.list_orders_tickets(),
            "escalations": db.list_escalations(limit=25),
            "sms_outbox": db.list_sms(limit=25),
            "tool_calls": db.list_tool_calls(limit=40),
        }

    @app.get("/api/dashboard/snapshot")
    async def dashboard_snapshot() -> dict[str, Any]:
        return _build_snapshot()

    @app.get("/api/calls")
    async def list_calls() -> dict[str, Any]:
        return {"calls": db.list_calls(limit=50)}

    @app.get("/api/calls/{call_sid}")
    async def get_call_detail(call_sid: str) -> dict[str, Any]:
        call = db.get_call(call_sid)
        if not call:
            raise HTTPException(status_code=404, detail="Call not found")
        return {
            "call": call,
            "transcript": db.get_transcript(call_sid),
            "tool_calls": db.list_tool_calls(call_sid=call_sid),
        }

    @app.get("/api/appointments")
    async def get_appointments() -> dict[str, Any]:
        return {
            "appointments": db.list_appointments(include_cancelled=True),
            "open_slots": db.list_available_slots(),
        }

    @app.post("/api/appointments")
    async def create_appointment(payload: BookAppointmentRequest) -> JSONResponse:
        res = db.book_appointment(
            patient_name=redact_pci(payload.patient_name),
            caller_phone=payload.caller_phone,
            provider=payload.provider,
            slot_start=payload.slot_start,
            reason=redact_pci(payload.reason),
            call_sid=payload.call_sid,
        )
        status_code = 201 if res.get("booked") else 409
        await hub.broadcast("state_snapshot", _build_snapshot())
        return JSONResponse(status_code=status_code, content=res)

    @app.delete("/api/appointments/{confirmation_code}")
    async def delete_appointment(confirmation_code: str) -> dict[str, Any]:
        res = db.cancel_appointment(confirmation_code)
        if not res.get("cancelled"):
            raise HTTPException(status_code=404, detail=res.get("message", "Not found"))
        await hub.broadcast("state_snapshot", _build_snapshot())
        return res

    @app.post("/api/calls/outbound")
    async def outbound_call_trigger(payload: OutboundCallRequest, request: Request) -> dict[str, Any]:
        req_base = reconstruct_external_url(str(request.base_url).rstrip("/"), request.headers, websocket=False)
        twiml_url = settings.resolved_http_url(f"/voice/inbound?lang={payload.language}", req_base)
        result = await twilio_client.trigger_outbound_call(
            to_number=payload.to_number,
            twiml_url=twiml_url,
            caller_name=payload.caller_name,
            language=payload.language,
        )
        await hub.broadcast("state_snapshot", _build_snapshot())
        return result

    @app.post("/api/demo/reset")
    async def reset_demo() -> dict[str, Any]:
        db.reset_demo_state()
        snap = _build_snapshot()
        await hub.broadcast("state_snapshot", snap)
        return {"status": "reset", "metrics": snap["metrics"]}

    return app


app = create_app()
