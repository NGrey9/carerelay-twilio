"""Lightweight async Twilio REST API client (Voice outbound calls & SMS) with local mock fallback."""

from __future__ import annotations

import secrets
from typing import Any

import httpx

from app.config import Settings
from app.database import CareRelayDatabase


class TwilioRestClient:
    """Calls Twilio REST API v2010-04-01 via httpx, or cleanly simulates when credentials are absent."""

    API_BASE = "https://api.twilio.com/2010-04-01"

    def __init__(self, settings: Settings, db: CareRelayDatabase) -> None:
        self.settings = settings
        self.db = db

    @property
    def is_live_configured(self) -> bool:
        return bool(
            self.settings.twilio_account_sid
            and self.settings.twilio_auth_token
            and self.settings.twilio_phone_number
        )

    async def send_sms(
        self,
        *,
        to_number: str,
        body: str,
        call_sid: str | None = None,
    ) -> dict[str, Any]:
        """Send an SMS confirmation via Twilio REST API or record simulated SMS locally."""
        if not self.is_live_configured:
            sim_sid = f"SM_SIM_{secrets.token_hex(8).upper()}"
            return self.db.record_sms(
                call_sid=call_sid,
                to_number=to_number,
                body=body,
                delivery_mode="simulated_local",
                twilio_sid=sim_sid,
                status="simulated_sent",
            )

        url = f"{self.API_BASE}/Accounts/{self.settings.twilio_account_sid}/Messages.json"
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.post(
                    url,
                    auth=(self.settings.twilio_account_sid, self.settings.twilio_auth_token),
                    data={
                        "To": to_number,
                        "From": self.settings.twilio_phone_number,
                        "Body": body,
                    },
                )
            if resp.status_code in (200, 201):
                payload = resp.json()
                return self.db.record_sms(
                    call_sid=call_sid,
                    to_number=to_number,
                    body=body,
                    delivery_mode="twilio_live",
                    twilio_sid=payload.get("sid"),
                    status=payload.get("status", "queued"),
                )
            return self.db.record_sms(
                call_sid=call_sid,
                to_number=to_number,
                body=body,
                delivery_mode="twilio_live_error",
                twilio_sid=None,
                status=f"http_{resp.status_code}",
            )
        except Exception as exc:
            return self.db.record_sms(
                call_sid=call_sid,
                to_number=to_number,
                body=body,
                delivery_mode="twilio_live_error",
                twilio_sid=None,
                status=f"error:{type(exc).__name__}",
            )

    async def trigger_outbound_call(
        self,
        *,
        to_number: str,
        twiml_url: str,
        caller_name: str = "Demo Judge",
        language: str = "en-US",
    ) -> dict[str, Any]:
        """Trigger a real Twilio outbound Voice call, or create a simulated demo call record."""
        if not self.is_live_configured:
            sim_sid = f"CA_OUT_{secrets.token_hex(10).upper()}"
            call = self.db.upsert_call(
                call_sid=sim_sid,
                session_id=f"VX_SIM_{secrets.token_hex(6).upper()}",
                caller_from=self.settings.twilio_phone_number or "+14155550199",
                caller_to=to_number,
                caller_name=caller_name,
                language=language,
                status="simulated_ringing",
                llm_provider=self.settings.resolved_llm_provider(),
            )
            return {
                "mode": "simulated_local",
                "call_sid": sim_sid,
                "to_number": to_number,
                "twiml_url": twiml_url,
                "status": "simulated_ringing",
                "message": (
                    "Twilio credentials are not set in .env; created a simulated outbound session. "
                    "Use the Interactive Browser Call Simulator to test live ConversationRelay audio & events."
                ),
                "call": call,
            }

        url = f"{self.API_BASE}/Accounts/{self.settings.twilio_account_sid}/Calls.json"
        async with httpx.AsyncClient(timeout=12.0) as client:
            resp = await client.post(
                url,
                auth=(self.settings.twilio_account_sid, self.settings.twilio_auth_token),
                data={
                    "To": to_number,
                    "From": self.settings.twilio_phone_number,
                    "Url": twiml_url,
                    "Method": "POST",
                },
            )
        if resp.status_code in (200, 201):
            payload = resp.json()
            call_sid = payload.get("sid", f"CA_{secrets.token_hex(8)}")
            call = self.db.upsert_call(
                call_sid=call_sid,
                caller_from=self.settings.twilio_phone_number,
                caller_to=to_number,
                caller_name=caller_name,
                language=language,
                status=payload.get("status", "queued"),
                llm_provider=self.settings.resolved_llm_provider(),
            )
            return {
                "mode": "twilio_live",
                "call_sid": call_sid,
                "to_number": to_number,
                "twiml_url": twiml_url,
                "status": payload.get("status", "queued"),
                "call": call,
            }
        return {
            "mode": "twilio_live_error",
            "status": f"http_{resp.status_code}",
            "error": resp.text[:300],
        }
