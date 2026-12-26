"""Twilio ConversationRelay WebSocket session controller with real async barge-in cancellation."""

from __future__ import annotations

import asyncio
import json
import secrets
import time
from typing import Any

from fastapi import WebSocket, WebSocketDisconnect

from app.config import Settings
from app.database import CareRelayDatabase, utc_now_iso
from app.llm_adapters import AgentTurnPlan, ConversationMemory, DualBrainAgentOrchestrator
from app.models import (
    DtmfEvent,
    ErrorEvent,
    InterruptEvent,
    OutgoingEndSession,
    OutgoingLanguage,
    OutgoingSendDigits,
    OutgoingTextToken,
    PromptEvent,
    SetupEvent,
)
from app.telemetry import DashboardHub
from app.tools import SUPPORTED_LANGUAGES, CareRelayToolExecutor
from app.triage import redact_sensitive

LANGUAGE_CYCLE = ["en-US", "vi-VN", "es-MX"]


def chunk_for_voice_stream(text: str, words_per_chunk: int = 4) -> list[str]:
    """Split spoken response into low-latency token chunks suitable for ConversationRelay TTS."""
    words = text.split()
    if not words:
        return []
    chunks: list[str] = []
    for i in range(0, len(words), words_per_chunk):
        chunk = " ".join(words[i : i + words_per_chunk])
        if i + words_per_chunk < len(words):
            chunk += " "
        chunks.append(chunk)
    return chunks


class ConversationRelaySession:
    """Manages one bidirectional Twilio ConversationRelay WebSocket connection."""

    def __init__(
        self,
        *,
        websocket: WebSocket,
        settings: Settings,
        db: CareRelayDatabase,
        tools: CareRelayToolExecutor,
        orchestrator: DualBrainAgentOrchestrator,
        hub: DashboardHub,
    ) -> None:
        self.ws = websocket
        self.settings = settings
        self.db = db
        self.tools = tools
        self.orchestrator = orchestrator
        self.hub = hub

        self.memory = ConversationMemory(
            call_sid=f"CA_PENDING_{secrets.token_hex(6).upper()}",
            language=settings.twilio_default_language,
        )
        self._active_stream_task: asyncio.Task[None] | None = None
        self._active_stream_total_chunks: int = 0
        self._active_stream_sent_chunks: int = 0
        self._active_stream_full_text: str = ""
        self._stream_delay_ms: int = settings.stream_token_delay_ms
        self._ws_send_lock = asyncio.Lock()
        self._ended = False

    async def _send_json(self, payload: dict[str, Any]) -> None:
        async with self._ws_send_lock:
            await self.ws.send_json(payload)

    async def _cancel_active_stream(self) -> None:
        if self._active_stream_task and not self._active_stream_task.done():
            self._active_stream_task.cancel()
            try:
                await self._active_stream_task
            except asyncio.CancelledError:
                pass
        self._active_stream_task = None

    async def run(self) -> None:
        """Main WebSocket receive loop handling Twilio ConversationRelay JSON events."""
        try:
            while not self._ended:
                raw = await self.ws.receive_text()
                try:
                    data = json.loads(raw)
                except json.JSONDecodeError:
                    await self._handle_error(ErrorEvent(type="error", description="Malformed JSON payload received"))
                    continue

                event_type = data.get("type")
                if event_type == "setup":
                    await self._handle_setup(SetupEvent.model_validate(data))
                elif event_type == "prompt":
                    await self._handle_prompt(PromptEvent.model_validate(data))
                elif event_type == "interrupt":
                    await self._handle_interrupt(InterruptEvent.model_validate(data))
                elif event_type == "dtmf":
                    await self._handle_dtmf(DtmfEvent.model_validate(data))
                elif event_type == "error":
                    await self._handle_error(ErrorEvent.model_validate(data))
                else:
                    await self._broadcast_and_log_system(
                        event_type="unknown_event",
                        content=f"Ignored unsupported event type: {event_type}",
                        metadata={"raw": data},
                    )
        except WebSocketDisconnect:
            pass
        finally:
            await self._cancel_active_stream()
            call = self.db.get_call(self.memory.call_sid)
            if call and call.get("status") == "active":
                updated = self.db.update_call(
                    self.memory.call_sid,
                    status="completed",
                    ended_at=utc_now_iso(),
                )
                await self.hub.broadcast(
                    "call_ended",
                    {"call": updated, "metrics": self.db.get_dashboard_metrics()},
                )

    async def _handle_setup(self, event: SetupEvent) -> None:
        call_sid = event.callSid or f"CA_SIM_{secrets.token_hex(6).upper()}"
        language = str(event.customParameters.get("language") or self.settings.twilio_default_language)
        if language not in SUPPORTED_LANGUAGES:
            language = self.settings.twilio_default_language

        self.memory.call_sid = call_sid
        self.memory.caller_phone = event.from_ or "+14155550199"
        self.memory.caller_name = event.callerName or str(event.customParameters.get("callerName") or "")
        self.memory.language = language

        demo_delay = event.customParameters.get("demoStreamDelayMs")
        if demo_delay is not None:
            try:
                self._stream_delay_ms = max(0, min(200, int(demo_delay)))
            except (TypeError, ValueError):
                pass

        call = self.db.upsert_call(
            call_sid=call_sid,
            session_id=event.sessionId,
            caller_from=self.memory.caller_phone,
            caller_to=event.to or self.settings.twilio_phone_number or "+14155550100",
            caller_name=self.memory.caller_name,
            language=language,
            status="active",
            llm_provider=self.settings.resolved_llm_provider(),
        )
        turn = self.db.add_transcript_turn(
            call_sid=call_sid,
            role="system",
            event_type="setup",
            content=f"ConversationRelay connected ({self.memory.caller_phone}, lang={language})",
            metadata={
                "sessionId": event.sessionId,
                "customParameters": event.customParameters,
            },
        )
        await self.hub.broadcast(
            "call_started",
            {
                "call": call,
                "turn": turn,
                "metrics": self.db.get_dashboard_metrics(),
            },
        )

    async def _handle_prompt(self, event: PromptEvent) -> None:
        raw_utterance = event.voicePrompt.strip()
        if not raw_utterance:
            return

        # Cancel any lingering previous stream before answering the new caller turn
        await self._cancel_active_stream()

        # Zero-leak PCI / PHI scrubbing BEFORE touching memory, SQLite, dashboard hub, or LLM
        redaction = redact_sensitive(raw_utterance)
        clean_utterance = redaction.clean_text

        started = time.perf_counter()
        self.memory.messages.append({"role": "user", "content": clean_utterance})
        updated_call = None
        if redaction.redacted:
            updated_call = self.db.increment_call_redactions(
                self.memory.call_sid,
                redaction.redaction_count,
            )

        user_turn = self.db.add_transcript_turn(
            call_sid=self.memory.call_sid,
            role="caller",
            event_type="prompt",
            content=clean_utterance,
            metadata={
                "lang": event.lang or self.memory.language,
                "last": event.last,
                "redacted": redaction.redacted,
                "redaction_categories": redaction.categories,
                "redaction_count": redaction.redaction_count,
                "luhn_cards_blocked": redaction.luhn_cards_blocked,
            },
        )
        await self.hub.broadcast(
            "transcript_turn",
            {
                "call_sid": self.memory.call_sid,
                "turn": user_turn,
                "call": updated_call,
                "metrics": self.db.get_dashboard_metrics(),
            },
        )
        if redaction.redacted:
            await self.hub.broadcast(
                "pci_redaction",
                {
                    "call_sid": self.memory.call_sid,
                    "clean_content": clean_utterance,
                    "categories": redaction.categories,
                    "redaction_count": redaction.redaction_count,
                    "luhn_cards_blocked": redaction.luhn_cards_blocked,
                    "metrics": self.db.get_dashboard_metrics(),
                },
            )

        plan = await self.orchestrator.handle_utterance(clean_utterance, self.memory)
        latency_ms = round((time.perf_counter() - started) * 1000.0, 2)
        await self._execute_turn_plan(plan, latency_ms)

    async def _execute_turn_plan(self, plan: AgentTurnPlan, latency_ms: float) -> None:
        # Update call confidence, severity & clinical flag
        call_updates: dict[str, Any] = {
            "confidence": plan.confidence,
            "severity": plan.severity,
            "language": self.memory.language,
        }
        if plan.clinical_flag:
            call_updates["clinical_flag"] = plan.clinical_flag
        updated_call = self.db.update_call(self.memory.call_sid, **call_updates)

        # Broadcast every tool call executed during this turn
        for tr in plan.tool_results:
            await self.hub.broadcast(
                "tool_call",
                {
                    "call_sid": self.memory.call_sid,
                    "tool": tr.model_dump(),
                    "appointments": self.db.list_appointments(),
                    "open_slots": self.db.list_available_slots(),
                    "sms_outbox": self.db.list_sms(),
                    "escalations": self.db.list_escalations(),
                    "metrics": self.db.get_dashboard_metrics(),
                },
            )
            if tr.tool_name == "escalate_to_human" and tr.success:
                await self.hub.broadcast(
                    "escalation_alert",
                    {
                        "call_sid": self.memory.call_sid,
                        "severity": plan.severity,
                        "clinical_flag": tr.result.get("clinical_flag", plan.clinical_flag),
                        "booking_blocked": bool(tr.result.get("booking_blocked", plan.booking_blocked)),
                        "ticket_id": tr.result.get("ticket_id"),
                        "summary": tr.result.get("handoff_payload", {}).get("summary", ""),
                        "target_queue": tr.result.get("target_queue"),
                        "handoff_payload": tr.result.get("handoff_payload", {}),
                    },
                )

        # 1. Emit ConversationRelay language switch event if requested
        if plan.switch_language:
            lang_msg = OutgoingLanguage(**plan.switch_language).model_dump()
            await self._send_json(lang_msg)
            await self.hub.broadcast(
                "language_switched",
                {"call_sid": self.memory.call_sid, **lang_msg},
            )

        # 2. Record assistant message in memory & SQLite before streaming tokens
        self.memory.messages.append({"role": "assistant", "content": plan.spoken_text})
        assistant_turn = self.db.add_transcript_turn(
            call_sid=self.memory.call_sid,
            role="assistant",
            event_type="text",
            content=plan.spoken_text,
            latency_ms=latency_ms,
            metadata={
                "provider": plan.provider_used,
                "confidence": plan.confidence,
                "severity": plan.severity,
                "clinical_flag": plan.clinical_flag,
                "booking_blocked": plan.booking_blocked,
            },
        )
        await self.hub.broadcast(
            "transcript_turn",
            {
                "call_sid": self.memory.call_sid,
                "turn": assistant_turn,
                "call": updated_call,
                "metrics": self.db.get_dashboard_metrics(),
            },
        )

        # 3. Stream text tokens inside a cancellable asyncio task (or await directly when ending / zero delay)
        delay_sec = self._stream_delay_ms / 1000.0
        if delay_sec <= 0 or plan.end_handoff is not None:
            await self._stream_response_frames(plan, delay_sec=delay_sec)
        else:
            self._active_stream_task = asyncio.create_task(
                self._stream_response_frames(plan, delay_sec=delay_sec)
            )

    async def _stream_response_frames(self, plan: AgentTurnPlan, *, delay_sec: float) -> None:
        chunks = chunk_for_voice_stream(plan.spoken_text)
        self._active_stream_total_chunks = len(chunks)
        self._active_stream_sent_chunks = 0
        self._active_stream_full_text = plan.spoken_text
        try:
            if not chunks:
                await self._send_json(OutgoingTextToken(token="", last=True, interruptible=True).model_dump())
            else:
                for idx, chunk in enumerate(chunks):
                    is_last = idx == len(chunks) - 1
                    frame = OutgoingTextToken(
                        token=chunk,
                        last=is_last,
                        interruptible=(plan.severity != "emergency"),
                    ).model_dump()
                    await self._send_json(frame)
                    self._active_stream_sent_chunks = idx + 1
                    if not is_last and delay_sec > 0:
                        await asyncio.sleep(delay_sec)
        finally:
            if self._active_stream_sent_chunks >= self._active_stream_total_chunks:
                self._active_stream_total_chunks = 0
                self._active_stream_sent_chunks = 0
                self._active_stream_full_text = ""

        # Emit ConversationRelay `sendDigits` if requested (e.g., dialing internal pharmacy extension)
        if plan.send_digits:
            digits_frame = OutgoingSendDigits(digits=plan.send_digits).model_dump()
            await self._send_json(digits_frame)
            digit_turn = self.db.add_transcript_turn(
                call_sid=self.memory.call_sid,
                role="assistant",
                event_type="sendDigits",
                content=f"Sent DTMF extension tones: {plan.send_digits}",
                metadata={"digits": plan.send_digits},
            )
            await self.hub.broadcast(
                "transcript_turn",
                {"call_sid": self.memory.call_sid, "turn": digit_turn},
            )

        # Emit ConversationRelay `end` message with JSON-encoded `handoffData`
        if plan.end_handoff is not None:
            handoff_str = json.dumps(plan.end_handoff, ensure_ascii=False)
            end_frame = OutgoingEndSession(handoffData=handoff_str).model_dump()
            await self._send_json(end_frame)
            final_status = "escalated" if plan.severity in ("urgent", "emergency") else "completed"
            updated_call = self.db.update_call(
                self.memory.call_sid,
                status=final_status,
                handoff_data=handoff_str,
                ended_at=utc_now_iso(),
            )
            end_turn = self.db.add_transcript_turn(
                call_sid=self.memory.call_sid,
                role="system",
                event_type="end",
                content=f"Session ended ({plan.end_handoff.get('reason', 'completed')})",
                metadata={"handoffData": plan.end_handoff},
            )
            await self.hub.broadcast(
                "call_ended",
                {
                    "call": updated_call,
                    "turn": end_turn,
                    "metrics": self.db.get_dashboard_metrics(),
                },
            )
            self._ended = True

    async def _handle_interrupt(self, event: InterruptEvent) -> None:
        """Handle real-time caller barge-in: cancel TTS stream and truncate memory to heard prefix."""
        was_streaming = bool(self._active_stream_task and not self._active_stream_task.done())
        chunks_total = self._active_stream_total_chunks
        chunks_sent = self._active_stream_sent_chunks
        chunks_cancelled = max(0, chunks_total - chunks_sent) if was_streaming else 0

        await self._cancel_active_stream()
        self._active_stream_total_chunks = 0
        self._active_stream_sent_chunks = 0
        self._active_stream_full_text = ""

        self.memory.interrupt_count += 1
        heard = redact_sensitive(event.utteranceUntilInterrupt.strip()).clean_text
        duration_ms = event.effective_duration_ms

        # Truncate the last assistant turn in memory to ONLY what the caller actually heard
        if self.memory.messages and self.memory.messages[-1]["role"] == "assistant":
            self.memory.messages[-1]["content"] = (
                f"{heard} [interrupted by caller]" if heard else "[interrupted by caller]"
            )

        updated_call = self.db.update_call(
            self.memory.call_sid,
            interrupt_count=self.memory.interrupt_count,
        )
        cut_detail = (
            f" · cut {chunks_cancelled}/{chunks_total} unsent TTS chunks immediately"
            if was_streaming and chunks_total > 0
            else ""
        )
        turn = self.db.add_transcript_turn(
            call_sid=self.memory.call_sid,
            role="system",
            event_type="interrupt",
            content=f"Caller barged in after {duration_ms}ms (heard: \"{heard or 'none'}\"){cut_detail}",
            metadata={
                "utteranceUntilInterrupt": heard,
                "durationMs": duration_ms,
                "tts_cut_immediately": was_streaming,
                "chunks_sent": chunks_sent,
                "chunks_total": chunks_total,
                "chunks_cancelled": chunks_cancelled,
            },
        )
        await self.hub.broadcast(
            "interrupt",
            {
                "call_sid": self.memory.call_sid,
                "turn": turn,
                "call": updated_call,
                "tts_cut_immediately": was_streaming,
                "chunks_sent": chunks_sent,
                "chunks_total": chunks_total,
                "chunks_cancelled": chunks_cancelled,
                "metrics": self.db.get_dashboard_metrics(),
            },
        )

    async def _handle_dtmf(self, event: DtmfEvent) -> None:
        """Handle live keypad digits sent by Twilio ConversationRelay (`type: dtmf`)."""
        await self._cancel_active_stream()

        started = time.perf_counter()
        digit = event.digit.strip()
        dtmf_turn = self.db.add_transcript_turn(
            call_sid=self.memory.call_sid,
            role="caller",
            event_type="dtmf",
            content=f"Pressed keypad digit [{digit}]",
            metadata={"digit": digit},
        )
        await self.hub.broadcast(
            "dtmf",
            {"call_sid": self.memory.call_sid, "digit": digit, "turn": dtmf_turn},
        )

        if digit == "1":
            plan = await self.orchestrator.handle_utterance("check available appointment slots", self.memory)
        elif digit == "2":
            plan = await self.orchestrator.handle_utterance("check prescription status RX-4091", self.memory)
        elif digit == "3":
            idx = LANGUAGE_CYCLE.index(self.memory.language) if self.memory.language in LANGUAGE_CYCLE else 0
            next_lang = LANGUAGE_CYCLE[(idx + 1) % len(LANGUAGE_CYCLE)]
            res = await self.tools.execute(
                call_sid=self.memory.call_sid,
                caller_phone=self.memory.caller_phone,
                tool_name="switch_language",
                arguments={"language_code": next_lang},
            )
            self.memory.language = next_lang
            spoken = {
                "en-US": "Switched to English. Press 1 for appointments, 2 for prescriptions, 9 for urgent triage, or speak anytime.",
                "vi-VN": "Đã chuyển sang tiếng Việt. Bấm phím 1 để đặt lịch khám, phím 2 để kiểm tra đơn thuốc, phím 9 cho cấp cứu, hoặc nói trực tiếp bất cứ lúc nào.",
                "es-MX": "Cambiado a español. Presione 1 para citas, 2 para recetas, 9 para emergencias, o hable en cualquier momento.",
            }[next_lang]
            plan = AgentTurnPlan(
                spoken_text=spoken,
                tool_results=[res],
                confidence=0.99,
                provider_used="dtmf_router",
                switch_language={
                    "ttsLanguage": next_lang,
                    "transcriptionLanguage": next_lang,
                },
            )
        elif digit == "9":
            plan = await self.orchestrator.handle_utterance("medical emergency immediate nurse triage", self.memory)
        elif digit == "0":
            plan = await self.orchestrator.handle_utterance("transfer me to a live human operator", self.memory)
        elif digit == "#":
            plan = AgentTurnPlan(
                spoken_text="Connecting you to Harbor Pharmacy desk by sending extension digits 2 4 0 1.",
                confidence=0.98,
                provider_used="dtmf_router",
                send_digits="2w401#",
            )
        else:
            plan = AgentTurnPlan(
                spoken_text=(
                    f"I received key {digit}. Press 1 for open appointments, 2 for prescription lookup, "
                    "3 to switch language, pound to dial the pharmacy desk, or 0 for a live agent."
                ),
                confidence=0.9,
                provider_used="dtmf_router",
            )

        latency_ms = round((time.perf_counter() - started) * 1000.0, 2)
        await self._execute_turn_plan(plan, latency_ms)

    async def _handle_error(self, event: ErrorEvent) -> None:
        """Gracefully handle asynchronous ConversationRelay `error` events without dropping the call."""
        await self._broadcast_and_log_system(
            event_type="error",
            content=f"ConversationRelay error: {event.description}",
            metadata={"code": event.code, "description": event.description},
        )
        recovery = OutgoingTextToken(
            token="Excuse me, I caught a brief audio glitch on the line. Could you please repeat that?",
            last=True,
            interruptible=True,
        ).model_dump()
        await self._send_json(recovery)

    async def _broadcast_and_log_system(
        self,
        *,
        event_type: str,
        content: str,
        metadata: dict[str, Any],
    ) -> None:
        turn = self.db.add_transcript_turn(
            call_sid=self.memory.call_sid,
            role="system",
            event_type=event_type,
            content=content,
            metadata=metadata,
        )
        await self.hub.broadcast(
            "transcript_turn",
            {"call_sid": self.memory.call_sid, "turn": turn},
        )
