"""Dual-Brain <1ms Emergency Red-Flag Triage, Language Detection & PCI Redaction."""

from __future__ import annotations

import re

from app.models import TriageAssessment

# Life-safety red flags across English, Vietnamese, and Spanish
EMERGENCY_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    (
        "cardiac_chest_pain",
        re.compile(
            r"\b(chest pain|crushing chest|heart attack|tightness in my chest|"
            r"đau ngực|đau thắt ngực|nhồi máu cơ tim|dolor de pecho|ataque al corazón)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "respiratory_distress",
        re.compile(
            r"\b(can'?t breathe|cannot breathe|shortness of breath|trouble breathing|choking|stopped breathing|"
            r"khó thở|không thở được|ngạt thở|no puedo respirar|falta de aire)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "stroke_neurological",
        re.compile(
            r"\b(stroke|face drooping|slurred speech|sudden numbness|seizure|unconscious|passed out|"
            r"đột quỵ|bất tỉnh|co giật|derrame cerebral|inconsciente)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "severe_bleeding_trauma",
        re.compile(
            r"\b(severe bleeding|bleeding heavily|won'?t stop bleeding|coughing up blood|severe head injury|"
            r"chảy máu nhiều|chảy máu không cầm|sangrado severo|hemorragia)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "anaphylaxis_overdose",
        re.compile(
            r"\b(throat swelling|anaphylaxis|severe allergic reaction|overdose|poisoning|"
            r"sốc phản vệ|quá liều|ngộ độc|sobredosis|anafilaxia)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "crisis_self_harm",
        re.compile(
            r"\b(want to die|kill myself|suicidal|harm myself|tự tử|muốn chết|suicidio)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "explicit_emergency",
        re.compile(
            r"\b(medical emergency|call 911|need an ambulance|cấp cứu|gọi xe cứu thương|emergencia médica)\b",
            re.IGNORECASE,
        ),
    ),
]

URGENT_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    (
        "high_fever_or_severe_pain",
        re.compile(
            r"\b(high fever|fever of 10[345]|severe pain|migraine|infection getting worse|"
            r"sốt cao|đau dữ dội|fiebre alta|dolor fuerte)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "human_agent_request",
        re.compile(
            r"\b(speak to a human|talk to a nurse|transfer me|live agent|representative|operator|"
            r"nói chuyện với nhân viên|chuyển máy|gặp y tá|hablar con una persona|operador)\b",
            re.IGNORECASE,
        ),
    ),
]

# PCI / sensitive number patterns (Twilio forbids PCI data in ConversationRelay handoffData)
_CARD_PATTERN = re.compile(r"\b(?:\d[ -]*?){13,19}\b")
_SSN_PATTERN = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")

VIETNAMESE_HINT = re.compile(
    r"(tiếng việt|vietnamese|xin chào|đặt lịch|hủy lịch|đổi lịch|đau ngực|khó thở|cấp cứu|đơn thuốc|kiểm tra|nhân viên|"
    r"[ăâđêôơưàáạảãèéẹẻẽìíịỉĩòóọỏõùúụủũỳýỵỷỹ])",
    re.IGNORECASE,
)

SPANISH_HINT = re.compile(
    r"\b(español|spanish|hola|cita|reservar|cancelar|reprogramar|receta|emergencia|dolor de pecho|operador|gracias)\b",
    re.IGNORECASE,
)

ENGLISH_SWITCH_HINT = re.compile(
    r"\b(switch to english|speak english|in english|tiếng anh|en inglés)\b",
    re.IGNORECASE,
)


def redact_pci(text: str) -> str:
    """Scrub payment card numbers and SSNs before storing or sending in handoffData."""
    redacted = _SSN_PATTERN.sub("[REDACTED-ID]", text)
    redacted = _CARD_PATTERN.sub("[REDACTED-CARD]", redacted)
    return redacted


def detect_language_preference(text: str, current_lang: str = "en-US") -> str | None:
    """Detect if the caller explicitly requests or speaks a different supported language."""
    if ENGLISH_SWITCH_HINT.search(text):
        return "en-US" if current_lang != "en-US" else None
    if VIETNAMESE_HINT.search(text):
        return "vi-VN" if current_lang != "vi-VN" else None
    if SPANISH_HINT.search(text):
        return "es-MX" if current_lang != "es-MX" else None
    return None


def assess_triage(text: str) -> TriageAssessment:
    """Run deterministic <1ms clinical red-flag triage on a caller utterance."""
    matched_emergency = [name for name, pat in EMERGENCY_PATTERNS if pat.search(text)]
    if matched_emergency:
        return TriageAssessment(
            is_emergency=True,
            severity="emergency",
            category=matched_emergency[0],
            matched_signals=matched_emergency,
            confidence=0.99,
            recommended_action="escalate_emergency_immediately",
            summary=f"Red-flag clinical alert detected ({', '.join(matched_emergency)}): {redact_pci(text)[:180]}",
        )

    matched_urgent = [name for name, pat in URGENT_PATTERNS if pat.search(text)]
    if matched_urgent:
        return TriageAssessment(
            is_emergency=False,
            severity="urgent",
            category=matched_urgent[0],
            matched_signals=matched_urgent,
            confidence=0.94,
            recommended_action="offer_priority_nurse_transfer"
            if "human_agent_request" in matched_urgent
            else "prioritize_urgent_care_slot",
            summary=f"Urgent caller signal ({', '.join(matched_urgent)}): {redact_pci(text)[:180]}",
        )

    return TriageAssessment(
        is_emergency=False,
        severity="routine",
        category="general",
        matched_signals=[],
        confidence=0.93,
        recommended_action="continue",
        summary="",
    )
