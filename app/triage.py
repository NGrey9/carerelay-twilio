"""Dual-Brain <1ms Emergency Red-Flag Triage, Language Detection & Luhn PCI/PHI Zero-Leak Redaction."""

from __future__ import annotations

import re

from app.models import RedactionReport, TriageAssessment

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
            r"khó thở|không thở được|ngạt thở|no puedo respirar|falta de aire|problemas para respirar)\b",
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
            r"\b(speak to a human|talk to a human|talk to a nurse|speak to a nurse|transfer me|live agent|"
            r"representative|operator|nói chuyện với nhân viên|chuyển máy|gặp y tá|hablar con una persona|operador)\b",
            re.IGNORECASE,
        ),
    ),
]

# PCI / PHI / Secret redaction patterns (Twilio forbids PCI data in ConversationRelay handoffData)
_SSN_HYPHEN_PATTERN = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
_SSN_CONTEXT_PATTERN = re.compile(
    r"(?i)\b(ssn|social security(?:\s+number)?)\s*(?:is|number|#|là|es|:)?\s*(\d{3}[ -]?\d{2}[ -]?\d{4})\b"
)
_CARD_CANDIDATE_PATTERN = re.compile(r"(?<!\d)\d(?:[ -]?\d){12,18}(?!\d)")
_CVV_PATTERN = re.compile(
    r"(?i)\b(cvv2?|cvc2?|security code|mã bảo mật|código de seguridad)\s*(?:is|là|es|:|#|=)?\s*(\d{3,4})\b"
)
_PASSWORD_PATTERN = re.compile(
    r"(?i)\b(password|passcode|pin code|pin|secret(?:\s+code)?|mật khẩu|mã pin|contraseña)\s*(?:is|là|es|:|=)?\s*(\S+)"
)
_PHI_DOB_PATTERN = re.compile(
    r"(?i)\b(dob|date of birth|birthday|ngày sinh|fecha de nacimiento)\s*(?:is|là|es|:|=)?\s*"
    r"(\d{1,2}[/-]\d{1,2}[/-]\d{2,4}|\d{4}-\d{2}-\d{2})\b"
)
_PHI_MRN_PATTERN = re.compile(
    r"(?i)\b(mrn|medical record(?:\s+number)?|member id|policy number)\s*(?:is|là|es|#|:|=)?\s*([A-Z0-9-]{4,16})\b"
)

# Uniquely Vietnamese words & diacritics (excluding bare Spanish acute accents á/é/í/ó/ú)
VIETNAMESE_HINT = re.compile(
    r"(tiếng việt|vietnamese|xin chào|đặt lịch|hủy lịch|huỷ lịch|đổi lịch|đau ngực|khó thở|cấp cứu|đơn thuốc|"
    r"kiểm tra|nhân viên|bác sĩ|giờ trống|tạm biệt|[ăâđêôơưàạảãèẹẻẽìịỉĩòọỏõùụủũỳýỵỷỹ])",
    re.IGNORECASE,
)

SPANISH_HINT = re.compile(
    r"(?:¿|ñ|\b(?:español|spanish|hola|cita|reservar|cancelar|reprogramar|receta|emergencia|"
    r"dolor de pecho|no puedo respirar|falta de aire|operador|gracias|quiero|necesito|"
    r"horario|horarios|disponible|disponibles|consulta|médic[oa]|cardiología|por favor|adiós)\b)",
    re.IGNORECASE,
)

ENGLISH_SWITCH_HINT = re.compile(
    r"\b(switch to english|speak english|in english|back to english|tiếng anh|en inglés)\b",
    re.IGNORECASE,
)


def is_luhn_valid(digits: str) -> bool:
    """Validate a 13-19 digit payment card number using the Luhn mod-10 algorithm."""
    clean = "".join(ch for ch in digits if ch.isdigit())
    if not (13 <= len(clean) <= 19):
        return False
    total = 0
    reverse_digits = clean[::-1]
    for idx, ch in enumerate(reverse_digits):
        val = int(ch)
        if idx % 2 == 1:
            val *= 2
            if val > 9:
                val -= 9
        total += val
    return total % 10 == 0


def redact_sensitive(text: str) -> RedactionReport:
    """Scrub Luhn/pattern payment cards, SSNs, CVVs, passwords, and explicit PHI before DB/LLM storage."""
    if not text:
        return RedactionReport(clean_text="")

    categories: list[str] = []
    redaction_count = 0
    luhn_cards_blocked = 0

    def _add_cat(name: str) -> None:
        if name not in categories:
            categories.append(name)

    clean = text

    # 1. Contextual & hyphenated SSNs
    def _sub_ssn_ctx(match: re.Match[str]) -> str:
        nonlocal redaction_count
        redaction_count += 1
        _add_cat("SSN")
        return f"{match.group(1)} [REDACTED-ID]"

    clean = _SSN_CONTEXT_PATTERN.sub(_sub_ssn_ctx, clean)

    def _sub_ssn_hyphen(_match: re.Match[str]) -> str:
        nonlocal redaction_count
        redaction_count += 1
        _add_cat("SSN")
        return "[REDACTED-ID]"

    clean = _SSN_HYPHEN_PATTERN.sub(_sub_ssn_hyphen, clean)

    # 2. Credit/Debit Card PANs (13-19 digits, Luhn-verified & high-risk PAN patterns)
    def _sub_card(match: re.Match[str]) -> str:
        nonlocal redaction_count, luhn_cards_blocked
        raw_val = match.group(0)
        digits = "".join(ch for ch in raw_val if ch.isdigit())
        if not (13 <= len(digits) <= 19):
            return raw_val
        redaction_count += 1
        if is_luhn_valid(digits):
            luhn_cards_blocked += 1
            _add_cat("PCI_CARD_LUHN")
        else:
            _add_cat("PCI_CARD_PATTERN")
        return "[REDACTED-CARD]"

    clean = _CARD_CANDIDATE_PATTERN.sub(_sub_card, clean)

    # 3. CVV / CVC / Security Codes
    def _sub_cvv(match: re.Match[str]) -> str:
        nonlocal redaction_count
        redaction_count += 1
        _add_cat("PCI_CVV")
        return f"{match.group(1)} [REDACTED-CVV]"

    clean = _CVV_PATTERN.sub(_sub_cvv, clean)

    # 4. Passwords / Passcodes / PINs / Secrets (preserve only outer sentence punctuation)
    def _sub_password(match: re.Match[str]) -> str:
        nonlocal redaction_count
        raw_token = match.group(2)
        if raw_token.startswith("[REDACTED"):
            return match.group(0)

        lead_chars = "\"'("
        trail_chars = ",;.?!\"')"
        lead_len = len(raw_token) - len(raw_token.lstrip(lead_chars))
        lead = raw_token[:lead_len]
        rest = raw_token[lead_len:]
        secret_core = rest.rstrip(trail_chars)
        trail = rest[len(secret_core) :]

        if not secret_core or secret_core.startswith("[REDACTED"):
            return match.group(0)

        redaction_count += 1
        _add_cat("AUTH_SECRET")
        return f"{match.group(1)} {lead}[REDACTED-SECRET]{trail}"

    clean = _PASSWORD_PATTERN.sub(_sub_password, clean)

    # 5. Explicit PHI (Date of Birth & Medical Record / Member IDs)
    def _sub_dob(match: re.Match[str]) -> str:
        nonlocal redaction_count
        redaction_count += 1
        _add_cat("PHI_DOB")
        return f"{match.group(1)} [REDACTED-PHI-DOB]"

    clean = _PHI_DOB_PATTERN.sub(_sub_dob, clean)

    def _sub_mrn(match: re.Match[str]) -> str:
        nonlocal redaction_count
        val = match.group(2)
        if val.startswith("[REDACTED"):
            return match.group(0)
        redaction_count += 1
        _add_cat("PHI_ID")
        return f"{match.group(1)} [REDACTED-PHI-ID]"

    clean = _PHI_MRN_PATTERN.sub(_sub_mrn, clean)

    return RedactionReport(
        clean_text=clean,
        redacted=redaction_count > 0,
        categories=categories,
        redaction_count=redaction_count,
        luhn_cards_blocked=luhn_cards_blocked,
    )


def redact_pci(text: str) -> str:
    """Scrub payment cards, SSNs, CVVs, passwords, and explicit PHI before storing or sending in handoffData."""
    return redact_sensitive(text).clean_text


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
    safe_text = redact_pci(text)
    matched_emergency = [name for name, pat in EMERGENCY_PATTERNS if pat.search(safe_text)]
    if matched_emergency:
        return TriageAssessment(
            is_emergency=True,
            severity="emergency",
            category=matched_emergency[0],
            matched_signals=matched_emergency,
            confidence=0.99,
            recommended_action="escalate_emergency_immediately",
            clinical_flag="EMERGENCY_ESCALATED",
            summary=f"Red-flag clinical alert detected ({', '.join(matched_emergency)}): {safe_text[:180]}",
        )

    matched_urgent = [name for name, pat in URGENT_PATTERNS if pat.search(safe_text)]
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
            clinical_flag="URGENT_TRIAGE",
            summary=f"Urgent caller signal ({', '.join(matched_urgent)}): {safe_text[:180]}",
        )

    return TriageAssessment(
        is_emergency=False,
        severity="routine",
        category="general",
        matched_signals=[],
        confidence=0.93,
        recommended_action="continue",
        clinical_flag="",
        summary="",
    )
