"""Tests for LLM adapter routing, OpenAI/Gemini tool-calling loops, fallback resilience, and PCI scrubbing."""

from __future__ import annotations

import asyncio
import json

import httpx

from app.config import Settings
from app.database import CareRelayDatabase
from app.llm_adapters import ConversationMemory, DualBrainAgentOrchestrator
from app.tools import CareRelayToolExecutor
from app.triage import assess_triage, redact_pci
from app.twilio_client import TwilioRestClient


def test_provider_resolution_modes():
    assert Settings(llm_provider="auto", openai_api_key="", gemini_api_key="").resolved_llm_provider() == "local"
    assert Settings(llm_provider="auto", openai_api_key="sk-test", gemini_api_key="").resolved_llm_provider() == "openai"
    assert Settings(llm_provider="auto", openai_api_key="", gemini_api_key="gm-test").resolved_llm_provider() == "gemini"
    assert Settings(llm_provider="local", openai_api_key="sk-test").resolved_llm_provider() == "local"


def test_triage_and_pci_redaction():
    triage_en = assess_triage("My father is having crushing chest pain right now")
    assert triage_en.is_emergency is True
    assert triage_en.severity == "emergency"

    triage_vi = assess_triage("Bệnh nhân bị khó thở và đau ngực")
    assert triage_vi.is_emergency is True

    triage_routine = assess_triage("Can I schedule a routine checkup for next Tuesday?")
    assert triage_routine.is_emergency is False
    assert triage_routine.severity == "routine"

    scrubbed = redact_pci("Card 4532-1234-5678-9010 and SSN 123-45-6789")
    assert "4532" not in scrubbed
    assert "123-45-6789" not in scrubbed
    assert "[REDACTED-CARD]" in scrubbed
    assert "[REDACTED-ID]" in scrubbed


def test_openai_adapter_tool_loop_and_fallback(tmp_path, monkeypatch):
    settings = Settings(
        database_path=str(tmp_path / "llm_openai.db"),
        llm_provider="openai",
        openai_api_key="sk-mock-key",
    )
    db = CareRelayDatabase(settings.resolved_db_path())
    tools = CareRelayToolExecutor(db, TwilioRestClient(settings, db))
    orchestrator = DualBrainAgentOrchestrator(settings, tools)

    call_count = {"n": 0}

    class FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url, headers=None, json=None, params=None):
            call_count["n"] += 1
            if call_count["n"] == 1:
                payload = {
                    "choices": [
                        {
                            "message": {
                                "role": "assistant",
                                "content": None,
                                "tool_calls": [
                                    {
                                        "id": "call_1",
                                        "type": "function",
                                        "function": {
                                            "name": "lookup_order_or_ticket",
                                            "arguments": '{"reference_code": "RX-4091"}',
                                        },
                                    }
                                ],
                            }
                        }
                    ]
                }
            else:
                payload = {
                    "choices": [
                        {
                            "message": {
                                "role": "assistant",
                                "content": "**Great news!** Prescription RX-4091 is ready at Window 2.",
                            }
                        }
                    ]
                }
            return httpx.Response(200, json=payload, request=httpx.Request("POST", url))

    monkeypatch.setattr("app.llm_adapters.httpx.AsyncClient", FakeAsyncClient)

    mem = ConversationMemory(call_sid="CA_OPENAI_1", caller_phone="+14155550101")
    plan = asyncio.run(orchestrator.handle_utterance("Check prescription RX-4091", mem))
    assert plan.provider_used == "openai"
    assert len(plan.tool_results) == 1
    assert plan.tool_results[0].tool_name == "lookup_order_or_ticket"
    assert plan.tool_results[0].success is True
    assert "**" not in plan.spoken_text
    assert "RX-4091" in plan.spoken_text

    # Now simulate API outage -> orchestrator seamlessly falls back to DeterministicLocalEngine!
    class FailingClient(FakeAsyncClient):
        async def post(self, url, **kwargs):
            raise httpx.ConnectError("upstream down")

    monkeypatch.setattr("app.llm_adapters.httpx.AsyncClient", FailingClient)
    fallback_plan = asyncio.run(orchestrator.handle_utterance("Check ORD-8821", mem))
    assert fallback_plan.provider_used == "local"
    assert "ORD-8821" in fallback_plan.spoken_text
    db.close()


def test_gemini_adapter_tool_loop(tmp_path, monkeypatch):
    settings = Settings(
        database_path=str(tmp_path / "llm_gemini.db"),
        llm_provider="gemini",
        gemini_api_key="gm-mock-key",
    )
    db = CareRelayDatabase(settings.resolved_db_path())
    tools = CareRelayToolExecutor(db, TwilioRestClient(settings, db))
    orchestrator = DualBrainAgentOrchestrator(settings, tools)

    step = {"n": 0}

    class FakeGeminiClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url, params=None, json=None):
            step["n"] += 1
            if step["n"] == 1:
                payload = {
                    "candidates": [
                        {
                            "content": {
                                "role": "model",
                                "parts": [
                                    {
                                        "functionCall": {
                                            "name": "check_available_slots",
                                            "args": {"specialty": "Cardiology"},
                                        }
                                    }
                                ],
                            }
                        }
                    ]
                }
            else:
                payload = {
                    "candidates": [
                        {
                            "content": {
                                "role": "model",
                                "parts": [
                                    {
                                        "text": "Dr. Marcus Patel has cardiology slots open on January 20 at 11 AM."
                                    }
                                ],
                            }
                        }
                    ]
                }
            return httpx.Response(200, json=payload, request=httpx.Request("POST", url))

    monkeypatch.setattr("app.llm_adapters.httpx.AsyncClient", FakeGeminiClient)

    mem = ConversationMemory(call_sid="CA_GEMINI_1", caller_phone="+14155550102")
    plan = asyncio.run(orchestrator.handle_utterance("Any cardiology slots?", mem))
    assert plan.provider_used == "gemini"
    assert len(plan.tool_results) == 1
    assert plan.tool_results[0].tool_name == "check_available_slots"
    assert "Dr. Marcus Patel" in plan.spoken_text
    db.close()
