"""Twilio X-Twilio-Signature HMAC-SHA1 request & WebSocket validator.

Implements the exact Twilio webhook signature algorithm documented at:
https://www.twilio.com/docs/usage/webhooks/webhooks-security
"""

from __future__ import annotations

import base64
import hashlib
import hmac
from collections.abc import Mapping
from urllib.parse import urlparse, urlunparse


def compute_twilio_signature(
    url: str,
    params: Mapping[str, str] | None,
    auth_token: str,
) -> str:
    """Compute the Base64-encoded HMAC-SHA1 Twilio signature.

    Algorithm:
    1. Start with the full request URL (including scheme, host, path, and query string).
    2. If POST form parameters are present, sort them alphabetically by key
       and append `key + value` to the string (no delimiter).
    3. Sign the UTF-8 encoded string using HMAC-SHA1 with `auth_token` as key.
    4. Return the Base64-encoded digest.
    """
    payload = url
    if params:
        for key in sorted(params.keys()):
            value = params[key]
            payload += f"{key}{'' if value is None else value}"

    digest = hmac.new(
        auth_token.encode("utf-8"),
        payload.encode("utf-8"),
        hashlib.sha1,
    ).digest()
    return base64.b64encode(digest).decode("utf-8")


def _candidate_urls(url: str) -> list[str]:
    """Generate URL variants matching Twilio's port/scheme normalization rules.

    Twilio signs URLs with or without default port numbers (80/443), and behind
    reverse proxies (ngrok, Fly.io, Render) X-Forwarded-Proto may rewrite scheme.
    """
    candidates = [url]
    parsed = urlparse(url)

    # Toggle explicit default port (Twilio's official RequestValidator checks both)
    if parsed.port is None:
        if parsed.scheme in ("https", "wss"):
            with_port = parsed._replace(netloc=f"{parsed.hostname}:443")
            candidates.append(urlunparse(with_port))
        elif parsed.scheme in ("http", "ws"):
            with_port = parsed._replace(netloc=f"{parsed.hostname}:80")
            candidates.append(urlunparse(with_port))
    else:
        if (parsed.scheme in ("https", "wss") and parsed.port == 443) or (
            parsed.scheme in ("http", "ws") and parsed.port == 80
        ):
            without_port = parsed._replace(netloc=parsed.hostname or "")
            candidates.append(urlunparse(without_port))

    return candidates


def validate_twilio_signature(
    url: str,
    params: Mapping[str, str] | None,
    signature: str | None,
    auth_token: str,
) -> bool:
    """Verify a Twilio `X-Twilio-Signature` header using constant-time comparison."""
    if not signature or not auth_token:
        return False

    for candidate in _candidate_urls(url):
        expected = compute_twilio_signature(candidate, params, auth_token)
        if hmac.compare_digest(expected, signature.strip()):
            return True
    return False


def reconstruct_external_url(
    raw_url: str,
    headers: Mapping[str, str],
    *,
    websocket: bool = False,
) -> str:
    """Reconstruct the public URL Twilio signed, honoring reverse-proxy headers."""
    parsed = urlparse(raw_url)
    proto = headers.get("x-forwarded-proto", "").split(",")[0].strip().lower()
    host = headers.get("x-forwarded-host", "").split(",")[0].strip() or headers.get("host", "").strip()

    scheme = parsed.scheme
    if proto:
        if websocket:
            scheme = "wss" if proto in ("https", "wss") else "ws"
        else:
            scheme = "https" if proto in ("https", "wss") else "http"
    elif websocket and scheme in ("http", "https"):
        scheme = "wss" if scheme == "https" else "ws"

    netloc = host or parsed.netloc
    return urlunparse(parsed._replace(scheme=scheme, netloc=netloc))
