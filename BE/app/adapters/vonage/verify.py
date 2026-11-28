"""`SecondFactor` over Vonage Verify v2 (SMS). Basic auth (API key:secret) on the sync routes.

POST https://api.nexmo.com/v2/verify
    body {workflow:[{channel:"sms",to}], brand} -> {request_id}
POST https://api.nexmo.com/v2/verify/{id}
    body {code} -> 200 {status:"completed"} or 4xx
"""

import logging

import httpx

log = logging.getLogger(__name__)

VERIFY_BASE_URL = "https://api.nexmo.com/v2/verify"


class VerifyUnavailable(Exception):
    """Vonage could not start a verification (network, 4xx/5xx). Surfaces as a generic 503."""


class VonageVerify:
    def __init__(
        self,
        *,
        api_key: str,
        api_secret: str,
        brand: str,
        transport: httpx.AsyncBaseTransport | None = None,
        base_url: str = VERIFY_BASE_URL,
    ) -> None:
        self._brand = brand
        self._base_url = base_url
        self._client = httpx.AsyncClient(
            auth=(api_key, api_secret),
            timeout=10.0,
            transport=transport,
        )

    async def start(self, phone: str) -> str:
        # Vonage wants E.164 digits without a leading "+" or "00".
        to = phone.strip().lstrip("+")
        body = {"brand": self._brand, "workflow": [{"channel": "sms", "to": to}]}
        try:
            r = await self._client.post(self._base_url, json=body)
        except httpx.HTTPError as exc:
            log.warning("vonage verify start failed: %s", type(exc).__name__)
            raise VerifyUnavailable from exc
        if r.status_code >= 300:
            log.warning("vonage verify start rejected: status=%s", r.status_code)
            raise VerifyUnavailable
        request_id = r.json().get("request_id")
        if not request_id:
            raise VerifyUnavailable
        return str(request_id)

    async def check(self, challenge_id: str, code: str) -> bool:
        """True only on 200 with status completed; any error is False."""
        try:
            r = await self._client.post(f"{self._base_url}/{challenge_id}", json={"code": code})
        except httpx.HTTPError as exc:
            log.warning("vonage verify check failed: %s", type(exc).__name__)
            return False
        if r.status_code != 200:
            return False
        return r.json().get("status") == "completed"

    async def aclose(self) -> None:
        await self._client.aclose()
