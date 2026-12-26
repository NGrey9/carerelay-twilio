"""Pydantic data models for Twilio ConversationRelay protocol, tools, and telemetry."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


# =============================================================================
# Twilio ConversationRelay Incoming WebSocket Events (Twilio -> Server)
# =============================================================================


class SetupEvent(BaseModel):
    type: Literal["setup"]
    sessionId: str = ""
    accountSid: str = ""
    callSid: str = ""
    parentCallSid: str | None = None
    from_: str = Field(default="", alias="from")
    to: str = ""
    forwardedFrom: str | None = None
    callType: str | None = None
    callerName: str | None = None
    direction: str | None = None
    callStatus: str | None = None
    customParameters: dict[str, Any] = Field(default_factory=dict)

    model_config = {"populate_by_name": True, "extra": "allow"}


class PromptEvent(BaseModel):
    type: Literal["prompt"]
    voicePrompt: str = ""
    lang: str | None = None
    last: bool = True

    model_config = {"extra": "allow"}


class InterruptEvent(BaseModel):
    type: Literal["interrupt"]
    utteranceUntilInterrupt: str = ""
    durationUntilInterruptMs: int | None = None
    durationMs: int | None = None

    model_config = {"extra": "allow"}

    @property
    def effective_duration_ms(self) -> int:
        if self.durationUntilInterruptMs is not None:
            return self.durationUntilInterruptMs
        if self.durationMs is not None:
            return self.durationMs
        return 0


class DtmfEvent(BaseModel):
    type: Literal["dtmf"]
    digit: str = ""

    model_config = {"extra": "allow"}


class ErrorEvent(BaseModel):
    type: Literal["error"]
    description: str = ""
    code: str | int | None = None

    model_config = {"extra": "allow"}


# =============================================================================
# Twilio ConversationRelay Outgoing WebSocket Events (Server -> Twilio)
# =============================================================================


class OutgoingTextToken(BaseModel):
    type: Literal["text"] = "text"
    token: str
    last: bool = False
    interruptible: bool = True


class OutgoingSendDigits(BaseModel):
    type: Literal["sendDigits"] = "sendDigits"
    digits: str


class OutgoingLanguage(BaseModel):
    type: Literal["language"] = "language"
    ttsLanguage: str
    transcriptionLanguage: str


class OutgoingEndSession(BaseModel):
    type: Literal["end"] = "end"
    handoffData: str | None = None


# =============================================================================
# Domain & API Models
# =============================================================================


class OutboundCallRequest(BaseModel):
    to_number: str = Field(..., min_length=4, max_length=32, description="Destination E.164 phone number")
    caller_name: str = Field(default="Demo Judge", max_length=80)
    language: str = Field(default="en-US")
    scenario_note: str = Field(default="Judge demo outbound test call", max_length=200)


class BookAppointmentRequest(BaseModel):
    patient_name: str = Field(..., min_length=1, max_length=100)
    caller_phone: str = Field(..., min_length=3, max_length=32)
    provider: str = Field(..., min_length=2, max_length=80)
    slot_start: str = Field(..., description="ISO datetime e.g. 2027-01-20T09:00")
    reason: str = Field(default="General consultation", max_length=200)
    call_sid: str | None = None


class ToolExecutionResult(BaseModel):
    tool_name: str
    arguments: dict[str, Any]
    result: dict[str, Any]
    success: bool
    latency_ms: float


class TriageAssessment(BaseModel):
    is_emergency: bool = False
    severity: Literal["routine", "urgent", "emergency"] = "routine"
    category: str = "general"
    matched_signals: list[str] = Field(default_factory=list)
    confidence: float = 0.92
    recommended_action: str = "continue"
    clinical_flag: str = ""
    summary: str = ""


class RedactionReport(BaseModel):
    clean_text: str
    redacted: bool = False
    categories: list[str] = Field(default_factory=list)
    redaction_count: int = 0
    luhn_cards_blocked: int = 0
