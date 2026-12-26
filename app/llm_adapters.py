"""Pluggable LLM Adapter Layer: Dual-Brain Safety Reflex + OpenAI + Gemini + Deterministic Local Engine."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

import httpx

from app.config import Settings
from app.models import ToolExecutionResult
from app.tools import SUPPORTED_LANGUAGES, TOOL_DEFINITIONS, CareRelayToolExecutor
from app.triage import assess_triage, detect_language_preference, redact_pci, redact_sensitive


@dataclass
class ConversationMemory:
    """Mutable per-call state maintained across turns and interruptions."""

    call_sid: str
    caller_phone: str = ""
    caller_name: str = ""
    language: str = "en-US"
    messages: list[dict[str, str]] = field(default_factory=list)
    last_offered_slots: list[dict[str, Any]] = field(default_factory=list)
    last_confirmation_code: str | None = None
    pending_intent: str | None = None
    interrupt_count: int = 0
    emergency_escalated: bool = False


@dataclass
class AgentTurnPlan:
    """Structured turn outcome emitted by an LLM adapter or the local deterministic engine."""

    spoken_text: str
    tool_results: list[ToolExecutionResult] = field(default_factory=list)
    confidence: float = 0.94
    severity: str = "routine"
    provider_used: str = "local"
    clinical_flag: str = ""
    booking_blocked: bool = False
    switch_language: dict[str, str] | None = None
    send_digits: str | None = None
    end_handoff: dict[str, Any] | None = None


def _clean_for_speech(text: str) -> str:
    """Strip markdown artifacts so TTS speaks cleanly and naturally."""
    cleaned = re.sub(r"[*_`#]+", "", text)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def _format_slot_spoken(slot_start: str, language: str = "en-US") -> str:
    """Format an ISO slot timestamp like 2027-01-20T10:30 into natural spoken phrasing."""
    match = re.match(r"(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})", slot_start)
    if not match:
        return slot_start
    _, month, day, hour_s, minute = match.groups()
    hour = int(hour_s)
    months_en = {
        "01": "January", "02": "February", "03": "March", "04": "April",
        "05": "May", "06": "June", "07": "July", "08": "August",
        "09": "September", "10": "October", "11": "November", "12": "December",
    }
    if language == "vi-VN":
        return f"{hour}:{minute} ngày {int(day)} tháng {int(month)}"
    if language == "es-MX":
        suffix = "de la tarde" if hour >= 12 else "de la mañana"
        hr12 = hour if 1 <= hour <= 12 else (hour - 12 if hour > 12 else 12)
        return f"el {int(day)} de enero a las {hr12}:{minute} {suffix}" if month == "01" else f"{day}/{month} a las {hour}:{minute}"
    ampm = "PM" if hour >= 12 else "AM"
    hr12 = hour if 1 <= hour <= 12 else (hour - 12 if hour > 12 else 12)
    return f"{months_en.get(month, month)} {int(day)} at {hr12}:{minute} {ampm}"


def _extract_iso_slot(text: str, offered_slots: list[dict[str, Any]]) -> str | None:
    """Extract an explicit ISO timestamp or fuzzy time mention matching clinic schedule."""
    iso = re.search(r"(202\d-\d{2}-\d{2}T\d{2}:\d{2})", text)
    if iso:
        return iso.group(1)

    # Match time like "10:30", "2:00 PM", "9:30 am", "14:00", "2 pm", "11 am"
    time_match = re.search(r"\b(\d{1,2})(?::(\d{2}))?\s*(am|pm|a\.m\.|p\.m\.)?\b", text, re.IGNORECASE)
    if time_match:
        hr = int(time_match.group(1))
        minute = time_match.group(2) or "00"
        meridiem = (time_match.group(3) or "").lower().replace(".", "")
        if meridiem == "pm" and hr < 12:
            hr += 12
        elif meridiem == "am" and hr == 12:
            hr = 0
        elif not meridiem and 1 <= hr <= 6:
            # Clinic afternoon hours heuristic (e.g. "at 2" -> 14:00)
            hr += 12
        hhmm = f"{hr:02d}:{minute}"
        if 7 <= hr <= 19:
            # Prefer matching date in offered_slots or explicit day mention
            day_hint = "2027-01-21" if re.search(r"\b(tomorrow|21|ngày mai|mañana)\b", text, re.IGNORECASE) else "2027-01-20"
            for s in offered_slots:
                if s["slot_start"].endswith(f"T{hhmm}"):
                    if day_hint == "2027-01-21" and not s["slot_start"].startswith("2027-01-21"):
                        continue
                    return s["slot_start"]
            return f"{day_hint}T{hhmm}"
    return None


def _extract_provider(text: str) -> str | None:
    lower = text.lower()
    if "chen" in lower or "sarah" in lower:
        return "Dr. Sarah Chen"
    if "patel" in lower or "marcus" in lower or "cardio" in lower or "tim mạch" in lower:
        return "Dr. Marcus Patel"
    if "rossi" in lower or "elena" in lower or "urgent" in lower or "khẩn" in lower:
        return "Dr. Elena Rossi"
    return None


def _extract_patient_name(text: str, default_name: str) -> str:
    patterns = [
        re.compile(r"\b(?:my name is|i am|i'm|this is|for)\s+([A-Z][a-z]+(?:\s+[A-Z][a-z]+)?)", re.IGNORECASE),
        re.compile(r"(?:tên tôi là|tôi là|cho)\s+([A-Za-zÀ-ỹ]+(?:\s+[A-Za-zÀ-ỹ]+)?)", re.IGNORECASE),
        re.compile(r"(?:mi nombre es|soy|para)\s+([A-Za-zÁÉÍÓÚÑáéíóúñ]+(?:\s+[A-Za-zÁÉÍÓÚÑáéíóúñ]+)?)", re.IGNORECASE),
    ]
    stopwords = {
        "a", "an", "the", "my", "tomorrow", "today", "dr", "doctor", "appointment",
        "general", "cardiology", "urgent", "me", "booking", "checkup", "this",
        "tôi", "mình", "bạn", "mí", "usted", "el", "la", "una", "un", "lịch", "khám", "cita",
    }
    for pat in patterns:
        match = pat.search(text)
        if match:
            candidate = match.group(1).strip()
            first_word = candidate.split()[0].lower()
            if first_word not in stopwords and len(candidate) >= 2:
                return candidate.title()
    return default_name or "Valued Caller"


def _extract_confirmation_code(text: str) -> str | None:
    match = re.search(r"\b(CR[- ]?\d{4})\b", text, re.IGNORECASE)
    if match:
        raw = match.group(1).upper().replace(" ", "")
        return raw if "-" in raw else f"{raw[:2]}-{raw[2:]}"
    return None


def _extract_order_code(text: str) -> str | None:
    match = re.search(r"\b((?:RX|ORD|TKT)[- ]?\d{3,5})\b", text, re.IGNORECASE)
    if match:
        raw = match.group(1).upper().replace(" ", "")
        if "-" not in raw:
            prefix = re.match(r"[A-Z]+", raw)
            if prefix:
                p = prefix.group(0)
                return f"{p}-{raw[len(p):]}"
        return raw
    return None


class DeterministicLocalEngine:
    """Zero-API-key, <5ms multilingual Voice AI engine with full tool execution."""

    def __init__(self, settings: Settings, tools: CareRelayToolExecutor) -> None:
        self.settings = settings
        self.tools = tools

    async def process_turn(self, utterance: str, memory: ConversationMemory) -> AgentTurnPlan:
        tool_results: list[ToolExecutionResult] = []
        switch_lang_payload: dict[str, str] | None = None
        lower = utterance.lower().strip()

        # 1. Dynamic language detection / explicit switch
        detected_lang = detect_language_preference(utterance, memory.language)
        if detected_lang:
            res = await self.tools.execute(
                call_sid=memory.call_sid,
                caller_phone=memory.caller_phone,
                tool_name="switch_language",
                arguments={"language_code": detected_lang},
            )
            tool_results.append(res)
            if res.success:
                memory.language = detected_lang
                switch_lang_payload = {
                    "ttsLanguage": SUPPORTED_LANGUAGES[detected_lang]["ttsLanguage"],
                    "transcriptionLanguage": SUPPORTED_LANGUAGES[detected_lang]["transcriptionLanguage"],
                }
                # If the caller ONLY asked to switch language, confirm warmly right away
                if len(lower.split()) <= 6 and not any(
                    k in lower
                    for k in ("book", "cancel", "reschedule", "đặt", "hủy", "đổi", "rx", "ord", "tkt", "cita", "slot", "lịch")
                ):
                    msg = {
                        "vi-VN": "Vâng, tôi đã chuyển sang tiếng Việt. Tôi có thể giúp bạn đặt lịch khám, tra cứu đơn thuốc, hoặc kết nối với y tá ngay bây giờ.",
                        "es-MX": "Por supuesto, he cambiado a español. Puedo ayudarle a reservar una cita, consultar una receta o conectarle con una enfermera.",
                        "en-US": "Sure thing, I have switched back to English. How can I help you today?",
                    }[detected_lang]
                    return AgentTurnPlan(
                        spoken_text=msg,
                        tool_results=tool_results,
                        confidence=0.98,
                        provider_used="local",
                        switch_language=switch_lang_payload,
                    )

        lang = memory.language

        # 2. Pharmacy / Billing internal IVR extension via ConversationRelay `sendDigits`
        if any(k in lower for k in ("pharmacy extension", "dial extension", "connect pharmacy", "nối máy nhà thuốc", "extensión de farmacia")):
            spoken = {
                "vi-VN": "Tôi đang bấm phím nội bộ nhà thuốc 2 4 0 1 giúp bạn ngay bây giờ.",
                "es-MX": "Estoy marcando la extensión de farmacia 2 4 0 1 ahora mismo.",
                "en-US": "I am dialing our pharmacy extension 2 4 0 1 for you right now.",
            }[lang]
            return AgentTurnPlan(
                spoken_text=spoken,
                tool_results=tool_results,
                confidence=0.97,
                provider_used="local",
                switch_language=switch_lang_payload,
                send_digits="2w401#",
            )

        # 3. Caller explicitly requests human operator / live nurse transfer
        if any(
            k in lower
            for k in (
                "speak to a human", "talk to a human", "live agent", "transfer me", "human operator",
                "talk to a nurse", "speak to a nurse", "billing specialist",
                "gặp nhân viên", "chuyển máy", "gặp y tá", "hablar con una persona", "operador",
            )
        ):
            res = await self.tools.execute(
                call_sid=memory.call_sid,
                caller_phone=memory.caller_phone,
                tool_name="escalate_to_human",
                arguments={
                    "severity": "urgent",
                    "reason": "caller_requested_human_transfer",
                    "summary": f"Caller requested live clinic specialist: {redact_pci(utterance)[:160]}",
                    "target_queue": "clinic_care_team",
                },
            )
            tool_results.append(res)
            ticket_id = res.result.get("ticket_id", "ESC-0000")
            spoken = {
                "vi-VN": f"Tôi đã tạo mã chuyển tiếp {ticket_id} kèm tóm tắt cuộc gọi và đang kết nối bạn với nhân viên trực ngay bây giờ.",
                "es-MX": f"He creado el boleto de transferencia {ticket_id} con su resumen y le estoy conectando con un agente ahora mismo.",
                "en-US": f"Of course. I have created handoff ticket {ticket_id} with our conversation summary and I am transferring you to a live care specialist right now.",
            }[lang]
            return AgentTurnPlan(
                spoken_text=spoken,
                tool_results=tool_results,
                confidence=0.96,
                severity="urgent",
                provider_used="local",
                switch_language=switch_lang_payload,
                end_handoff=res.result.get("handoff_payload"),
            )

        # 4. Prescription / Order / Support Ticket lookup
        order_code = _extract_order_code(utterance)
        if order_code or any(k in lower for k in ("prescription", "refill", "order status", "package", "shipment", "ticket", "đơn thuốc", "đơn hàng", "receta")):
            if not order_code:
                spoken = {
                    "vi-VN": "Bạn vui lòng đọc mã đơn thuốc hoặc mã đơn hàng, ví dụ R X 4 0 9 1 hoặc O R D 8 8 2 1 để tôi tra cứu ngay nhé.",
                    "es-MX": "Por favor dígame el código de su receta o pedido, por ejemplo R X 4 0 9 1 o O R D 8 8 2 1.",
                    "en-US": "I would be glad to check that for you. Could you share your prescription, order, or ticket code, such as R X 4 0 9 1 or O R D 8 8 2 1?",
                }[lang]
                memory.pending_intent = "lookup_order"
                return AgentTurnPlan(
                    spoken_text=spoken,
                    tool_results=tool_results,
                    confidence=0.92,
                    provider_used="local",
                    switch_language=switch_lang_payload,
                )

            res = await self.tools.execute(
                call_sid=memory.call_sid,
                caller_phone=memory.caller_phone,
                tool_name="lookup_order_or_ticket",
                arguments={"reference_code": order_code},
            )
            tool_results.append(res)
            if res.success:
                item = res.result
                spoken = {
                    "vi-VN": f"Mã {item['reference_code']} của {item['customer_name']} hiện đang ở trạng thái {item['status']}. {item['details']} Bạn có cần tôi nối máy nhà thuốc không?",
                    "es-MX": f"El código {item['reference_code']} para {item['customer_name']} tiene estado {item['status']}. {item['details']}",
                    "en-US": f"I found {item['reference_code']} for {item['customer_name']}. Status is {item['status']}. {item['details']} Would you like me to dial the pharmacy extension or help with anything else?",
                }[lang]
                return AgentTurnPlan(
                    spoken_text=spoken,
                    tool_results=tool_results,
                    confidence=0.97,
                    provider_used="local",
                    switch_language=switch_lang_payload,
                )
            spoken = {
                "vi-VN": f"Tôi chưa tìm thấy mã {order_code} trong hệ thống. Bạn có thể kiểm tra lại mã, ví dụ R X 4 0 9 1 hoặc R X 5 5 1 2.",
                "es-MX": f"No encontré el código {order_code}. Puede probar con códigos como R X 4 0 9 1 o O R D 8 8 2 1.",
                "en-US": f"I could not find a record matching {order_code}. Please double-check the code, for example R X 4 0 9 1 or O R D 8 8 2 1, or say transfer me to reach a specialist.",
            }[lang]
            return AgentTurnPlan(
                spoken_text=spoken,
                tool_results=tool_results,
                confidence=0.86,
                provider_used="local",
                switch_language=switch_lang_payload,
            )

        # 5. Cancel Appointment
        if any(k in lower for k in ("cancel", "hủy lịch", "huỷ lịch", "cancelar")):
            code = _extract_confirmation_code(utterance) or memory.last_confirmation_code
            if not code:
                spoken = {
                    "vi-VN": "Bạn cho tôi xin mã xác nhận lịch hẹn dạng C R kèm 4 chữ số để tôi hủy giúp bạn nhé.",
                    "es-MX": "Por favor indíqueme su código de confirmación C R para cancelar su cita.",
                    "en-US": "Sure, please share your confirmation code starting with C R so I can cancel your appointment.",
                }[lang]
                return AgentTurnPlan(
                    spoken_text=spoken,
                    tool_results=tool_results,
                    confidence=0.91,
                    provider_used="local",
                    switch_language=switch_lang_payload,
                )
            res = await self.tools.execute(
                call_sid=memory.call_sid,
                caller_phone=memory.caller_phone,
                tool_name="cancel_appointment",
                arguments={"confirmation_code": code},
            )
            tool_results.append(res)
            if res.success:
                released = _format_slot_spoken(res.result["released_slot"], lang)
                spoken = {
                    "vi-VN": f"Tôi đã hủy thành công lịch hẹn {code} với bác sĩ {res.result['provider']} lúc {released}. Bạn có muốn đặt khung giờ khác không?",
                    "es-MX": f"He cancelado su cita {code} con {res.result['provider']} del {released}.",
                    "en-US": f"Done. I have cancelled appointment {code} with {res.result['provider']} for {released} and released that slot. Would you like to book a different time?",
                }[lang]
            else:
                spoken = {
                    "vi-VN": f"Tôi không tìm thấy lịch hẹn đang hoạt động với mã {code}. Bạn vui lòng đọc lại mã xác nhận nhé.",
                    "es-MX": f"No encontré una cita activa con el código {code}.",
                    "en-US": f"I could not find an active appointment under {code}. Could you repeat the confirmation code?",
                }[lang]
            return AgentTurnPlan(
                spoken_text=spoken,
                tool_results=tool_results,
                confidence=0.95 if res.success else 0.85,
                provider_used="local",
                switch_language=switch_lang_payload,
            )

        # 6. Reschedule Appointment
        if any(k in lower for k in ("reschedule", "move my appointment", "change my appointment", "change it to", "move it to", "đổi lịch", "chuyển lịch", "reprogramar")):
            code = _extract_confirmation_code(utterance) or memory.last_confirmation_code
            new_slot = _extract_iso_slot(utterance, memory.last_offered_slots)
            provider = _extract_provider(utterance)

            if not code:
                spoken = {
                    "vi-VN": "Bạn cho tôi xin mã xác nhận C R để tôi đổi lịch giúp bạn nhé.",
                    "es-MX": "Por favor comparta su código C R para reprogramar la cita.",
                    "en-US": "I can reschedule that right away. What is your confirmation code starting with C R?",
                }[lang]
                return AgentTurnPlan(
                    spoken_text=spoken,
                    tool_results=tool_results,
                    confidence=0.9,
                    provider_used="local",
                    switch_language=switch_lang_payload,
                )

            if not new_slot:
                slots_res = await self.tools.execute(
                    call_sid=memory.call_sid,
                    caller_phone=memory.caller_phone,
                    tool_name="check_available_slots",
                    arguments={"provider": provider} if provider else {},
                )
                tool_results.append(slots_res)
                slots = slots_res.result.get("slots", [])[:3]
                memory.last_offered_slots = slots
                if slots:
                    opts = ", ".join(
                        f"{s['provider']} on {_format_slot_spoken(s['slot_start'], lang)}" for s in slots
                    )
                    spoken = {
                        "vi-VN": f"Tôi có các khung giờ trống để đổi cho mã {code}: {opts}. Bạn muốn chuyển sang giờ nào?",
                        "es-MX": f"Tengo estos horarios disponibles para mover la cita {code}: {opts}. ¿Cuál prefiere?",
                        "en-US": f"I can move booking {code} to one of these open slots: {opts}. Which time works best for you?",
                    }[lang]
                else:
                    spoken = "All listed slots are currently full. Would you like me to connect you with our scheduling desk?"
                return AgentTurnPlan(
                    spoken_text=spoken,
                    tool_results=tool_results,
                    confidence=0.92,
                    provider_used="local",
                    switch_language=switch_lang_payload,
                )

            res = await self.tools.execute(
                call_sid=memory.call_sid,
                caller_phone=memory.caller_phone,
                tool_name="reschedule_appointment",
                arguments={
                    "confirmation_code": code,
                    "new_slot_start": new_slot,
                    "new_provider": provider,
                },
            )
            tool_results.append(res)
            if res.success:
                new_spoken = _format_slot_spoken(res.result["slot_start"], lang)
                spoken = {
                    "vi-VN": f"Đã đổi lịch thành công cho mã {code}. Lịch mới của bạn là với {res.result['provider']} lúc {new_spoken}, và tôi vừa gửi tin nhắn xác nhận.",
                    "es-MX": f"Su cita {code} ha sido movida con {res.result['provider']} para {new_spoken}. Le envié un mensaje de confirmación.",
                    "en-US": f"All set! I moved booking {code} to {res.result['provider']} on {new_spoken}, and sent an updated SMS confirmation.",
                }[lang]
            else:
                alts = res.result.get("alternatives", [])[:2]
                alt_text = ", ".join(
                    f"{a['provider']} on {_format_slot_spoken(a['slot_start'], lang)}" for a in alts
                )
                spoken = f"That slot is not available for rescheduling. Open options include {alt_text}. Which one would you prefer?"
            return AgentTurnPlan(
                spoken_text=spoken,
                tool_results=tool_results,
                confidence=0.96 if res.success else 0.88,
                provider_used="local",
                switch_language=switch_lang_payload,
            )

        # 7. Book Appointment or Check Availability
        explicit_slot = _extract_iso_slot(utterance, memory.last_offered_slots)
        provider_hint = _extract_provider(utterance)
        specialty_hint = None
        if any(k in lower for k in ("cardiology", "heart", "tim mạch", "cardiología")):
            specialty_hint = "Cardiology"
        elif any(k in lower for k in ("urgent", "fever", "khẩn", "sốt", "urgencias")):
            specialty_hint = "Urgent Care"
        elif any(k in lower for k in ("general", "checkup", "tổng quát", "general")):
            specialty_hint = "General Medicine"

        wants_booking = any(
            k in lower
            for k in (
                "book", "schedule", "appointment", "see a doctor", "slot", "available", "availability",
                "đặt lịch", "khám", "giờ trống", "bác sĩ", "cita", "reservar", "horario",
            )
        ) or (memory.pending_intent == "book_appointment" and (explicit_slot or provider_hint))

        if wants_booking:
            memory.pending_intent = "book_appointment"
            if explicit_slot:
                # Resolve matching provider for this slot if caller didn't name one
                chosen_provider = provider_hint
                if not chosen_provider:
                    slots_check = await self.tools.execute(
                        call_sid=memory.call_sid,
                        caller_phone=memory.caller_phone,
                        tool_name="check_available_slots",
                        arguments={"specialty": specialty_hint} if specialty_hint else {},
                    )
                    tool_results.append(slots_check)
                    for s in slots_check.result.get("slots", []):
                        if s["slot_start"] == explicit_slot:
                            chosen_provider = s["provider"]
                            break
                    if not chosen_provider:
                        chosen_provider = "Dr. Sarah Chen"

                patient_name = _extract_patient_name(utterance, memory.caller_name)
                memory.caller_name = patient_name
                book_res = await self.tools.execute(
                    call_sid=memory.call_sid,
                    caller_phone=memory.caller_phone,
                    tool_name="book_appointment",
                    arguments={
                        "patient_name": patient_name,
                        "provider": chosen_provider,
                        "slot_start": explicit_slot,
                        "reason": redact_pci(utterance)[:120],
                    },
                )
                tool_results.append(book_res)
                if book_res.success:
                    b = book_res.result
                    memory.last_confirmation_code = b["confirmation_code"]
                    memory.pending_intent = None
                    slot_spoken = _format_slot_spoken(b["slot_start"], lang)
                    spoken = {
                        "vi-VN": (
                            f"Tôi đã đặt lịch thành công cho {b['patient_name']} với bác sĩ {b['provider']} "
                            f"vào lúc {slot_spoken}. Mã xác nhận của bạn là {b['confirmation_code']}, và tin nhắn SMS đã được gửi."
                        ),
                        "es-MX": (
                            f"Confirmado. Reservé su cita para {b['patient_name']} con {b['provider']} "
                            f"el {slot_spoken}. Su código de confirmación es {b['confirmation_code']} y le envié un SMS."
                        ),
                        "en-US": (
                            f"Confirmed! I booked {b['patient_name']} with {b['provider']} on {slot_spoken}. "
                            f"Your confirmation code is {b['confirmation_code']}, and I just texted the details to your phone. "
                            f"Is there anything else I can help with?"
                        ),
                    }[lang]
                    return AgentTurnPlan(
                        spoken_text=spoken,
                        tool_results=tool_results,
                        confidence=0.98,
                        provider_used="local",
                        switch_language=switch_lang_payload,
                    )

                # Slot conflict / double-booking prevented gracefully!
                alts = book_res.result.get("alternatives", [])[:2]
                memory.last_offered_slots = alts
                alt_str = ", ".join(
                    f"{a['provider']} on {_format_slot_spoken(a['slot_start'], lang)}" for a in alts
                )
                spoken = {
                    "vi-VN": f"Rất tiếc khung giờ đó vừa có người đặt trước. Tôi còn các khung giờ trống sau: {alt_str}. Bạn có muốn chọn khung giờ này không?",
                    "es-MX": f"Lo siento, ese horario ya está reservado. Tengo disponibilidad con {alt_str}. ¿Cuál prefiere?",
                    "en-US": f"That slot is already booked, so I prevented a double booking. The next open times are {alt_str}. Would you like me to reserve one of those instead?",
                }[lang]
                return AgentTurnPlan(
                    spoken_text=spoken,
                    tool_results=tool_results,
                    confidence=0.95,
                    provider_used="local",
                    switch_language=switch_lang_payload,
                )

            # No specific time yet: list real open slots from SQLite
            slots_res = await self.tools.execute(
                call_sid=memory.call_sid,
                caller_phone=memory.caller_phone,
                tool_name="check_available_slots",
                arguments={
                    k: v
                    for k, v in (("provider", provider_hint), ("specialty", specialty_hint))
                    if v is not None
                },
            )
            tool_results.append(slots_res)
            slots = slots_res.result.get("slots", [])[:3]
            memory.last_offered_slots = slots
            if slots:
                options = "; ".join(
                    f"{s['provider']} ({s['specialty']}) on {_format_slot_spoken(s['slot_start'], lang)}"
                    for s in slots
                )
                spoken = {
                    "vi-VN": f"Hiện tại {self.settings.clinic_name} còn các khung giờ trống sau: {options}. Bạn muốn đặt khung giờ nào và tên bệnh nhân là gì?",
                    "es-MX": f"Actualmente tenemos estos horarios disponibles: {options}. ¿Cuál desea reservar?",
                    "en-US": f"I checked our live schedule at {self.settings.clinic_name}. We have openings with {options}. Which time works best, and what name should I put on the booking?",
                }[lang]
            else:
                spoken = "I checked our calendar and there are no open slots matching that filter. Would you like me to transfer you to our scheduling team?"
            return AgentTurnPlan(
                spoken_text=spoken,
                tool_results=tool_results,
                confidence=0.95,
                provider_used="local",
                switch_language=switch_lang_payload,
            )

        # 8. Goodbye / Wrap-up -> End ConversationRelay session cleanly
        if any(k in lower for k in ("goodbye", "bye", "that's all", "nothing else", "no thanks", "hang up", "tạm biệt", "cảm ơn đủ rồi", "adiós", "eso es todo")):
            spoken = {
                "vi-VN": f"Cảm ơn bạn đã gọi đến {self.settings.clinic_name}. Chúc bạn thật nhiều sức khỏe. Tạm biệt!",
                "es-MX": f"Gracias por llamar a {self.settings.clinic_name}. Que tenga un excelente día. Hasta luego.",
                "en-US": f"Thank you for calling {self.settings.clinic_name}. Take care, and goodbye!",
            }[lang]
            return AgentTurnPlan(
                spoken_text=spoken,
                tool_results=tool_results,
                confidence=0.97,
                provider_used="local",
                switch_language=switch_lang_payload,
                end_handoff={
                    "reason": "caller_completed_conversation",
                    "severity": "routine",
                    "targetQueue": "none",
                    "summary": "Caller finished request cleanly.",
                    "callSid": memory.call_sid,
                    "pciSanitized": True,
                },
            )

        # 9. PCI / PHI Redaction Privacy Confirmation (when caller shared sensitive info without another intent)
        if "[REDACTED-" in utterance:
            spoken = {
                "vi-VN": (
                    "Để bảo mật thông tin PCI và PHI của bạn, CareRelay đã tự động che toàn bộ số thẻ, mã bảo mật, "
                    "số định danh và mật khẩu trước khi lưu hệ thống. Bạn vui lòng không đọc mật khẩu hay số thẻ qua điện thoại. "
                    "Tôi có thể giúp bạn đặt lịch khám hoặc kiểm tra đơn thuốc như R X 4 0 9 1."
                ),
                "es-MX": (
                    "Por su seguridad PCI y PHI, CareRelay redactó automáticamente sus datos sensibles antes de guardarlos. "
                    "Por favor no comparta tarjetas ni contraseñas por voz. Puedo ayudarle con citas o recetas como R X 4 0 9 1."
                ),
                "en-US": (
                    "For your privacy and PCI compliance, I automatically redacted your payment card, SSN, CVV, and secret details "
                    "before storing anything in our database or passing text to any AI model. Please avoid reading card numbers or passwords aloud. "
                    "How else can I help with appointments or prescriptions like R X 4 0 9 1?"
                ),
            }[lang]
            return AgentTurnPlan(
                spoken_text=spoken,
                tool_results=tool_results,
                confidence=0.98,
                provider_used="local",
                switch_language=switch_lang_payload,
            )

        # 10. General greeting / helpful guidance
        spoken = {
            "vi-VN": (
                f"Xin chào! Tôi là trợ lý thoại AI của {self.settings.clinic_name}. "
                "Tôi có thể giúp bạn đặt, đổi hoặc hủy lịch khám, tra cứu đơn thuốc như R X 4 0 9 1, "
                "hoặc kết nối khẩn cấp với y tá trực. Bạn cần hỗ trợ gì hôm nay?"
            ),
            "es-MX": (
                f"Hola, soy el asistente de voz de {self.settings.clinic_name}. "
                "Puedo ayudarle a reservar o cambiar citas, consultar recetas como R X 4 0 9 1, "
                "o conectarle con una enfermera. ¿En qué puedo ayudarle?"
            ),
            "en-US": (
                f"Hello! I am CareRelay at {self.settings.clinic_name}. "
                "I can check open doctor slots, book or reschedule appointments, look up prescriptions or orders like R X 4 0 9 1, "
                "switch languages to Vietnamese or Spanish, or connect you straight to a nurse. How can I help you today?"
            ),
        }[lang]
        return AgentTurnPlan(
            spoken_text=spoken,
            tool_results=tool_results,
            confidence=0.91,
            provider_used="local",
            switch_language=switch_lang_payload,
        )


class OpenAIAdapter:
    """Async OpenAI Chat Completions tool-calling adapter via httpx."""

    def __init__(self, settings: Settings, tools: CareRelayToolExecutor) -> None:
        self.settings = settings
        self.tools = tools

    def _system_prompt(self, memory: ConversationMemory) -> str:
        return (
            f"You are CareRelay, a concise, empathetic real-time voice receptionist for {self.settings.clinic_name}. "
            f"Respond in plain spoken language (no markdown, no bullet points, under 3 short sentences) in language {memory.language}. "
            "Always call tools to verify schedule availability, book/reschedule/cancel appointments, lookup orders, switch language, or escalate."
        )

    async def process_turn(self, utterance: str, memory: ConversationMemory) -> AgentTurnPlan:
        tool_results: list[ToolExecutionResult] = []
        switch_lang: dict[str, str] | None = None
        end_handoff: dict[str, Any] | None = None
        severity = "routine"

        messages: list[dict[str, Any]] = [{"role": "system", "content": self._system_prompt(memory)}]
        for msg in memory.messages[-8:]:
            messages.append({"role": msg["role"], "content": msg["content"]})
        messages.append({"role": "user", "content": utterance})

        url = f"{self.settings.openai_base_url.rstrip('/')}/chat/completions"
        headers = {
            "Authorization": f"Bearer {self.settings.openai_api_key}",
            "Content-Type": "application/json",
        }

        async with httpx.AsyncClient(timeout=20.0) as client:
            for _ in range(3):
                resp = await client.post(
                    url,
                    headers=headers,
                    json={
                        "model": self.settings.openai_model,
                        "messages": messages,
                        "tools": TOOL_DEFINITIONS,
                        "tool_choice": "auto",
                        "temperature": 0.2,
                    },
                )
                resp.raise_for_status()
                choice = resp.json()["choices"][0]["message"]
                tool_calls = choice.get("tool_calls") or []
                if not tool_calls:
                    text = _clean_for_speech(choice.get("content") or "How else can I assist you?")
                    return AgentTurnPlan(
                        spoken_text=text,
                        tool_results=tool_results,
                        confidence=0.95,
                        severity=severity,
                        provider_used="openai",
                        switch_language=switch_lang,
                        end_handoff=end_handoff,
                    )

                messages.append(choice)
                for tc in tool_calls:
                    fn_name = tc["function"]["name"]
                    fn_args = json.loads(tc["function"].get("arguments") or "{}")
                    exec_res = await self.tools.execute(
                        call_sid=memory.call_sid,
                        caller_phone=memory.caller_phone,
                        tool_name=fn_name,
                        arguments=fn_args,
                    )
                    tool_results.append(exec_res)
                    if fn_name == "switch_language" and exec_res.success:
                        memory.language = exec_res.result["ttsLanguage"]
                        switch_lang = {
                            "ttsLanguage": exec_res.result["ttsLanguage"],
                            "transcriptionLanguage": exec_res.result["transcriptionLanguage"],
                        }
                    if fn_name == "escalate_to_human" and exec_res.success:
                        severity = exec_res.result.get("severity", "urgent")
                        end_handoff = exec_res.result.get("handoff_payload")
                    if fn_name == "book_appointment" and exec_res.success:
                        memory.last_confirmation_code = exec_res.result.get("confirmation_code")

                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": tc["id"],
                            "content": json.dumps(exec_res.result),
                        }
                    )

        return AgentTurnPlan(
            spoken_text="I have updated your request. Is there anything else I can assist you with?",
            tool_results=tool_results,
            confidence=0.9,
            severity=severity,
            provider_used="openai",
            switch_language=switch_lang,
            end_handoff=end_handoff,
        )


class GeminiAdapter:
    """Async Google Gemini generateContent function-calling adapter via httpx."""

    def __init__(self, settings: Settings, tools: CareRelayToolExecutor) -> None:
        self.settings = settings
        self.tools = tools

    def _gemini_function_declarations(self) -> list[dict[str, Any]]:
        decls = []
        for item in TOOL_DEFINITIONS:
            fn = item["function"]
            decls.append(
                {
                    "name": fn["name"],
                    "description": fn["description"],
                    "parameters": fn["parameters"],
                }
            )
        return decls

    async def process_turn(self, utterance: str, memory: ConversationMemory) -> AgentTurnPlan:
        tool_results: list[ToolExecutionResult] = []
        switch_lang: dict[str, str] | None = None
        end_handoff: dict[str, Any] | None = None
        severity = "routine"

        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{self.settings.gemini_model}:generateContent"
        )
        contents: list[dict[str, Any]] = []
        for msg in memory.messages[-8:]:
            role = "model" if msg["role"] == "assistant" else "user"
            contents.append({"role": role, "parts": [{"text": msg["content"]}]})
        contents.append({"role": "user", "parts": [{"text": utterance}]})

        system_instruction = {
            "parts": [
                {
                    "text": (
                        f"You are CareRelay, a concise real-time voice receptionist for {self.settings.clinic_name}. "
                        f"Speak naturally without markdown in language {memory.language} in 1 to 3 short sentences. "
                        "Use tools for schedule checks, bookings, reschedules, cancellations, order lookups, language switching, and escalations."
                    )
                }
            ]
        }

        async with httpx.AsyncClient(timeout=20.0) as client:
            for _ in range(3):
                resp = await client.post(
                    url,
                    params={"key": self.settings.gemini_api_key},
                    json={
                        "systemInstruction": system_instruction,
                        "contents": contents,
                        "tools": [{"functionDeclarations": self._gemini_function_declarations()}],
                    },
                )
                resp.raise_for_status()
                parts = resp.json()["candidates"][0]["content"].get("parts", [])
                fn_calls = [p["functionCall"] for p in parts if "functionCall" in p]
                if not fn_calls:
                    text = " ".join(p.get("text", "") for p in parts if "text" in p)
                    return AgentTurnPlan(
                        spoken_text=_clean_for_speech(text or "How else can I help you?"),
                        tool_results=tool_results,
                        confidence=0.95,
                        severity=severity,
                        provider_used="gemini",
                        switch_language=switch_lang,
                        end_handoff=end_handoff,
                    )

                contents.append({"role": "model", "parts": parts})
                response_parts: list[dict[str, Any]] = []
                for call in fn_calls:
                    fn_name = call["name"]
                    fn_args = call.get("args") or {}
                    exec_res = await self.tools.execute(
                        call_sid=memory.call_sid,
                        caller_phone=memory.caller_phone,
                        tool_name=fn_name,
                        arguments=fn_args,
                    )
                    tool_results.append(exec_res)
                    if fn_name == "switch_language" and exec_res.success:
                        memory.language = exec_res.result["ttsLanguage"]
                        switch_lang = {
                            "ttsLanguage": exec_res.result["ttsLanguage"],
                            "transcriptionLanguage": exec_res.result["transcriptionLanguage"],
                        }
                    if fn_name == "escalate_to_human" and exec_res.success:
                        severity = exec_res.result.get("severity", "urgent")
                        end_handoff = exec_res.result.get("handoff_payload")
                    if fn_name == "book_appointment" and exec_res.success:
                        memory.last_confirmation_code = exec_res.result.get("confirmation_code")

                    response_parts.append(
                        {
                            "functionResponse": {
                                "name": fn_name,
                                "response": exec_res.result,
                            }
                        }
                    )
                contents.append({"role": "user", "parts": response_parts})

        return AgentTurnPlan(
            spoken_text="Your request is complete. Is there anything else I can assist you with?",
            tool_results=tool_results,
            confidence=0.9,
            severity=severity,
            provider_used="gemini",
            switch_language=switch_lang,
            end_handoff=end_handoff,
        )


class DualBrainAgentOrchestrator:
    """Combines <1ms deterministic safety triage with pluggable OpenAI/Gemini/Local LLM engines."""

    def __init__(self, settings: Settings, tools: CareRelayToolExecutor) -> None:
        self.settings = settings
        self.tools = tools
        self.local_engine = DeterministicLocalEngine(settings, tools)
        self.openai_adapter = OpenAIAdapter(settings, tools)
        self.gemini_adapter = GeminiAdapter(settings, tools)

    async def handle_utterance(self, utterance: str, memory: ConversationMemory) -> AgentTurnPlan:
        # Step 0: Zero-Leak PCI/PHI Redaction before triage, storage, or any LLM call
        redaction = redact_sensitive(utterance)
        clean_utterance = redaction.clean_text

        # Step 1: <1ms Deterministic Emergency Red-Flag Pre-Screener (never delayed by LLM)
        detected_lang = detect_language_preference(clean_utterance, memory.language)
        triage = assess_triage(clean_utterance)
        if triage.is_emergency or memory.emergency_escalated:
            memory.emergency_escalated = True
            tool_results: list[ToolExecutionResult] = []
            switch_lang_payload: dict[str, str] | None = None
            if detected_lang:
                lang_res = await self.tools.execute(
                    call_sid=memory.call_sid,
                    caller_phone=memory.caller_phone,
                    tool_name="switch_language",
                    arguments={"language_code": detected_lang},
                )
                tool_results.append(lang_res)
                if lang_res.success:
                    memory.language = detected_lang
                    switch_lang_payload = {
                        "ttsLanguage": SUPPORTED_LANGUAGES[detected_lang]["ttsLanguage"],
                        "transcriptionLanguage": SUPPORTED_LANGUAGES[detected_lang]["transcriptionLanguage"],
                    }

            esc_reason = triage.category if triage.is_emergency else "emergency_escalated_booking_blocked"
            esc_summary = (
                triage.summary
                if triage.is_emergency
                else f"EMERGENCY_ESCALATED lock active; routine LLM scheduling blocked: {clean_utterance[:160]}"
            )
            esc_res = await self.tools.execute(
                call_sid=memory.call_sid,
                caller_phone=memory.caller_phone,
                tool_name="escalate_to_human",
                arguments={
                    "severity": "emergency",
                    "clinical_flag": "EMERGENCY_ESCALATED",
                    "reason": esc_reason,
                    "summary": esc_summary,
                    "target_queue": "emergency_triage_nurse",
                },
            )
            tool_results.append(esc_res)
            ticket_id = esc_res.result.get("ticket_id", "ESC-911")
            spoken = {
                "vi-VN": (
                    f"Cảnh báo khẩn cấp: nếu bạn đang nguy hiểm tính mạng, hãy gọi cấp cứu 1 1 5 ngay lập tức. "
                    f"Hệ thống đã khóa đặt lịch thường, gắn cờ EMERGENCY_ESCALATED với mã {ticket_id} và đang nối máy trực tiếp tới y tá trực cấp cứu ngay bây giờ."
                ),
                "es-MX": (
                    f"Alerta de emergencia: si corre peligro inmediato, llame al 9 1 1 ahora mismo. "
                    f"Se bloqueó la reserva de citas de rutina, activé la bandera EMERGENCY_ESCALATED con el boleto {ticket_id} y le conecto con la enfermera de emergencia de inmediato."
                ),
                "en-US": (
                    f"This sounds like a medical emergency. If you are in immediate danger, please hang up and call 9 1 1 right away. "
                    f"Routine appointment booking has been blocked, I have logged EMERGENCY_ESCALATED ticket {ticket_id} with your symptoms, "
                    f"and I am transferring you to our on-call emergency triage nurse right now."
                ),
            }[memory.language]
            return AgentTurnPlan(
                spoken_text=spoken,
                tool_results=tool_results,
                confidence=triage.confidence if triage.is_emergency else 0.99,
                severity="emergency",
                clinical_flag="EMERGENCY_ESCALATED",
                booking_blocked=True,
                provider_used="safety_reflex",
                switch_language=switch_lang_payload,
                end_handoff=esc_res.result.get("handoff_payload"),
            )

        # Step 2: Route sanitized utterance to configured LLM adapter with graceful resilience fallback to Local Engine
        provider = self.settings.resolved_llm_provider()
        if provider == "openai":
            try:
                plan = await self.openai_adapter.process_turn(clean_utterance, memory)
            except Exception:
                plan = await self.local_engine.process_turn(clean_utterance, memory)
        elif provider == "gemini":
            try:
                plan = await self.gemini_adapter.process_turn(clean_utterance, memory)
            except Exception:
                plan = await self.local_engine.process_turn(clean_utterance, memory)
        else:
            plan = await self.local_engine.process_turn(clean_utterance, memory)

        had_redaction = redaction.redacted or ("[REDACTED-" in clean_utterance)
        if had_redaction and "redacted" not in plan.spoken_text.lower() and "che" not in plan.spoken_text.lower() and "redactó" not in plan.spoken_text.lower():
            prefix = {
                "vi-VN": "Lưu ý bảo mật: tôi đã tự động che thông tin thẻ và mật khẩu nhạy cảm trước khi lưu. ",
                "es-MX": "Aviso de seguridad: redacté automáticamente sus datos sensibles antes de guardarlos. ",
                "en-US": "For your security, I automatically redacted your sensitive card, SSN, or secret details before saving anything. ",
            }[memory.language]
            plan.spoken_text = prefix + plan.spoken_text

        return plan
