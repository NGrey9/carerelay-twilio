"""Safe, constrained tool registry & executor for CareRelay Voice AI."""

from __future__ import annotations

import time
from typing import Any

from app.database import CareRelayDatabase
from app.models import ToolExecutionResult
from app.triage import redact_pci
from app.twilio_client import TwilioRestClient

SUPPORTED_LANGUAGES: dict[str, dict[str, str]] = {
    "en-US": {"name": "English", "ttsLanguage": "en-US", "transcriptionLanguage": "en-US"},
    "vi-VN": {"name": "Vietnamese", "ttsLanguage": "vi-VN", "transcriptionLanguage": "vi-VN"},
    "es-MX": {"name": "Spanish", "ttsLanguage": "es-MX", "transcriptionLanguage": "es-MX"},
}

# Standard OpenAI / Gemini compatible JSON schema tool definitions
TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "check_available_slots",
            "description": "Check open clinic appointment slots in SQLite, optionally filtered by date, provider, or specialty.",
            "parameters": {
                "type": "object",
                "properties": {
                    "date_prefix": {"type": "string", "description": "Optional YYYY-MM-DD filter"},
                    "provider": {"type": "string", "description": "Optional doctor name (e.g. Dr. Sarah Chen)"},
                    "specialty": {"type": "string", "description": "Optional specialty (General Medicine, Cardiology, Urgent Care)"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "book_appointment",
            "description": "Atomically book an open clinic appointment slot with double-booking protection and send SMS confirmation.",
            "parameters": {
                "type": "object",
                "properties": {
                    "patient_name": {"type": "string"},
                    "provider": {"type": "string"},
                    "slot_start": {"type": "string", "description": "ISO slot timestamp e.g. 2027-01-20T10:30"},
                    "reason": {"type": "string"},
                },
                "required": ["patient_name", "provider", "slot_start"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "reschedule_appointment",
            "description": "Atomically move an existing appointment by confirmation code (e.g. CR-1042) to a new open slot.",
            "parameters": {
                "type": "object",
                "properties": {
                    "confirmation_code": {"type": "string"},
                    "new_slot_start": {"type": "string"},
                    "new_provider": {"type": "string"},
                },
                "required": ["confirmation_code", "new_slot_start"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "cancel_appointment",
            "description": "Cancel an active appointment by confirmation code and immediately release the slot.",
            "parameters": {
                "type": "object",
                "properties": {
                    "confirmation_code": {"type": "string"},
                },
                "required": ["confirmation_code"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "lookup_order_or_ticket",
            "description": "Look up prescription refill, lab shipment, or billing ticket status by reference code (e.g. RX-4091, ORD-8821, TKT-305).",
            "parameters": {
                "type": "object",
                "properties": {
                    "reference_code": {"type": "string"},
                },
                "required": ["reference_code"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "escalate_to_human",
            "description": "Create a structured non-PCI escalation ticket and trigger Twilio ConversationRelay handoff to a human triage nurse or operator.",
            "parameters": {
                "type": "object",
                "properties": {
                    "severity": {"type": "string", "enum": ["routine", "urgent", "emergency"]},
                    "reason": {"type": "string"},
                    "summary": {"type": "string"},
                    "target_queue": {"type": "string"},
                },
                "required": ["severity", "reason", "summary"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "switch_language",
            "description": "Switch Twilio ConversationRelay TTS & STT language dynamically mid-call.",
            "parameters": {
                "type": "object",
                "properties": {
                    "language_code": {"type": "string", "enum": ["en-US", "vi-VN", "es-MX"]},
                },
                "required": ["language_code"],
            },
        },
    },
]


def _sanitize_value(value: Any) -> Any:
    """Recursively redact PCI/PHI strings before persisting tool arguments or audit logs."""
    if isinstance(value, str):
        return redact_pci(value)
    if isinstance(value, dict):
        return {k: _sanitize_value(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_sanitize_value(v) for v in value]
    return value


class CareRelayToolExecutor:
    """Executes constrained domain tools with audit logging and latency tracking."""

    def __init__(self, db: CareRelayDatabase, twilio_client: TwilioRestClient) -> None:
        self.db = db
        self.twilio_client = twilio_client

    async def execute(
        self,
        *,
        call_sid: str,
        caller_phone: str,
        tool_name: str,
        arguments: dict[str, Any],
    ) -> ToolExecutionResult:
        started = time.perf_counter()
        success = True
        result: dict[str, Any]

        try:
            if tool_name == "check_available_slots":
                slots = self.db.list_available_slots(
                    date_prefix=arguments.get("date_prefix"),
                    provider=arguments.get("provider"),
                    specialty=arguments.get("specialty"),
                )
                result = {"available_count": len(slots), "slots": slots[:6]}

            elif tool_name == "book_appointment":
                patient_name = str(arguments.get("patient_name") or "Valued Patient")
                provider = str(arguments.get("provider") or "Dr. Sarah Chen")
                slot_start = str(arguments.get("slot_start") or "")
                reason = str(arguments.get("reason") or "General consultation")
                booking = self.db.book_appointment(
                    patient_name=patient_name,
                    caller_phone=caller_phone or "+14155550100",
                    provider=provider,
                    slot_start=slot_start,
                    reason=reason,
                    call_sid=call_sid,
                )
                success = bool(booking.get("booked"))
                if success:
                    sms_body = (
                        f"Harbor Health Clinic confirmed: {booking['confirmation_code']} "
                        f"with {booking['provider']} at {booking['slot_start']}. "
                        f"Reply or call back anytime to reschedule."
                    )
                    sms_record = await self.twilio_client.send_sms(
                        to_number=caller_phone or "+14155550100",
                        body=sms_body,
                        call_sid=call_sid,
                    )
                    booking["sms_confirmation"] = {
                        "status": sms_record["status"],
                        "delivery_mode": sms_record["delivery_mode"],
                    }
                result = booking

            elif tool_name == "reschedule_appointment":
                res = self.db.reschedule_appointment(
                    confirmation_code=str(arguments.get("confirmation_code") or ""),
                    new_slot_start=str(arguments.get("new_slot_start") or ""),
                    new_provider=arguments.get("new_provider"),
                )
                success = bool(res.get("rescheduled"))
                if success:
                    await self.twilio_client.send_sms(
                        to_number=caller_phone or "+14155550100",
                        body=(
                            f"Harbor Health Clinic updated booking {res['confirmation_code']}: "
                            f"{res['provider']} at {res['slot_start']}."
                        ),
                        call_sid=call_sid,
                    )
                result = res

            elif tool_name == "cancel_appointment":
                res = self.db.cancel_appointment(str(arguments.get("confirmation_code") or ""))
                success = bool(res.get("cancelled"))
                result = res

            elif tool_name == "lookup_order_or_ticket":
                code = str(arguments.get("reference_code") or "").strip().upper()
                item = self.db.lookup_order_or_ticket(code)
                if item:
                    result = {"found": True, **item}
                else:
                    success = False
                    result = {
                        "found": False,
                        "reference_code": code,
                        "message": f"No prescription, order, or ticket matched {code}.",
                        "known_examples": ["RX-4091", "RX-5512", "ORD-8821", "TKT-305"],
                    }

            elif tool_name == "escalate_to_human":
                severity = str(arguments.get("severity") or "urgent")
                if severity not in ("routine", "urgent", "emergency"):
                    severity = "urgent"
                clinical_flag = str(
                    arguments.get("clinical_flag")
                    or ("EMERGENCY_ESCALATED" if severity == "emergency" else "HUMAN_HANDOFF")
                )
                target_queue = str(
                    arguments.get("target_queue")
                    or ("emergency_triage_nurse" if severity == "emergency" else "clinic_care_team")
                )
                reason = redact_pci(str(arguments.get("reason") or "caller_requested_escalation"))
                summary = redact_pci(str(arguments.get("summary") or "Caller escalated to live operator."))
                booking_blocked = severity == "emergency" or clinical_flag == "EMERGENCY_ESCALATED"
                handoff_payload = {
                    "reason": reason,
                    "severity": severity,
                    "clinicalFlag": clinical_flag,
                    "bookingBlocked": booking_blocked,
                    "targetQueue": target_queue,
                    "summary": summary,
                    "callSid": call_sid,
                    "pciSanitized": True,
                }
                ticket = self.db.create_escalation(
                    call_sid=call_sid,
                    caller_phone=caller_phone or "unknown",
                    severity=severity,
                    target_queue=target_queue,
                    reason=reason,
                    summary=summary,
                    handoff_payload=handoff_payload,
                    clinical_flag=clinical_flag,
                )
                handoff_payload["ticketId"] = ticket["ticket_id"]
                result = {
                    "escalated": True,
                    "ticket_id": ticket["ticket_id"],
                    "severity": severity,
                    "clinical_flag": clinical_flag,
                    "booking_blocked": booking_blocked,
                    "target_queue": target_queue,
                    "handoff_payload": handoff_payload,
                }

            elif tool_name == "switch_language":
                lang = str(arguments.get("language_code") or "en-US")
                if lang not in SUPPORTED_LANGUAGES:
                    success = False
                    result = {
                        "switched": False,
                        "error": f"Unsupported language '{lang}'. Supported: {list(SUPPORTED_LANGUAGES.keys())}",
                    }
                else:
                    self.db.update_call(call_sid, language=lang)
                    result = {"switched": True, **SUPPORTED_LANGUAGES[lang]}

            else:
                success = False
                result = {"error": f"Unknown tool: {tool_name}"}

        except Exception as exc:
            success = False
            result = {"error": str(exc)}

        latency_ms = round((time.perf_counter() - started) * 1000.0, 2)
        safe_args = _sanitize_value(arguments)
        self.db.record_tool_call(
            call_sid=call_sid,
            tool_name=tool_name,
            arguments=safe_args,
            result=result,
            success=success,
            latency_ms=latency_ms,
        )
        return ToolExecutionResult(
            tool_name=tool_name,
            arguments=safe_args,
            result=result,
            success=success,
            latency_ms=latency_ms,
        )
