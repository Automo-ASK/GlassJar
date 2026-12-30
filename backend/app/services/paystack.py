"""Paystack API client: the active payment rail.

Paystack works in kobo and the rest of the app works in naira `Decimal`s, so
the conversion happens here and nowhere else.
"""

import hashlib
import hmac
import logging
import re
import time
from datetime import datetime, timedelta, timezone
from decimal import ROUND_CEILING, Decimal
from typing import Optional
from urllib.parse import quote

import httpx

from app.config import settings

logger = logging.getLogger(__name__)

# How long a payer has to make the transfer. Paystack accepts 15 minutes to
# 8 hours. Ticket seat holds (services/events.py) are sized to outlast this.
ACCOUNT_LIFETIME = timedelta(minutes=30)

# Oldest `Paystack-Signature` timestamp we accept, to stop replays.
SIGNATURE_TOLERANCE_SECONDS = 300

# Paystack's fee on local payments: 1.5% + ₦100, the ₦100 waived under ₦2,500,
# capped at ₦2,000. https://paystack.com/pricing
FEE_RATE = Decimal("0.015")
FEE_FLAT = Decimal(100)
FEE_FLAT_FROM = Decimal(2500)
FEE_CAP = Decimal(2000)

_HEX_SHA512 = re.compile(r"[0-9a-f]{128}")


class PaystackError(Exception):
    """`status_code` is None when no response came back, so we can't know
    whether Paystack acted on the request."""

    def __init__(self, status_code: Optional[int], message: str):
        self.status_code = status_code
        self.message = message
        super().__init__(f"Paystack {status_code}: {message}")

    @property
    def outcome_unknown(self) -> bool:
        return self.status_code is None or self.status_code >= 500


def to_kobo(amount: Decimal) -> int:
    return int((Decimal(amount) * 100).to_integral_value())


def from_kobo(amount) -> Decimal:
    return Decimal(str(amount or 0)) / 100


def amount_with_fee(amount: Decimal) -> Decimal:
    """What to charge so that `amount` is left after Paystack takes its fee.

    The fee applies to the whole charge, itself included, so it is divided
    out rather than added on. Rounded up to a whole naira: the payer has to
    type this figure exactly into their bank app.
    """
    if amount <= 0:
        return Decimal(0)
    keep = 1 - FEE_RATE
    total = amount / keep
    if total >= FEE_FLAT_FROM:
        total = min((amount + FEE_FLAT) / keep, amount + FEE_CAP)
    whole = total.to_integral_value(rounding=ROUND_CEILING)
    # Rounding can itself reach the point where the flat fee starts.
    if total < FEE_FLAT_FROM <= whole:
        whole = ((amount + FEE_FLAT) / keep).to_integral_value(rounding=ROUND_CEILING)
    return whole


class PaystackService:
    async def _request(
        self,
        method: str,
        path: str,
        *,
        json: Optional[dict] = None,
        params: Optional[dict] = None,
    ) -> dict:
        if not settings.paystack_secret_key:
            raise PaystackError(400, "Payments are not set up yet (no Paystack key)")
        try:
            async with httpx.AsyncClient(timeout=20) as client:
                resp = await client.request(
                    method,
                    f"{settings.paystack_base_url}{path}",
                    headers={"Authorization": f"Bearer {settings.paystack_secret_key}"},
                    json=json,
                    params=params,
                )
        except httpx.HTTPError as e:
            logger.warning("paystack %s %s failed: %r", method, path, e)
            raise PaystackError(None, "Could not reach Paystack")

        try:
            body = resp.json()
        except ValueError:
            body = {}
        if not isinstance(body, dict):
            body = {}
        if resp.status_code >= 400 or not body.get("status"):
            logger.warning(
                "paystack %s %s -> %d: %s", method, path, resp.status_code, resp.text[:500]
            )
            # A 2xx we can't read is as uncertain as a 5xx.
            code = resp.status_code
            if code < 400:
                code = 400 if body.get("status") is False else 502
            raise PaystackError(code, body.get("message") or "Paystack returned an error")
        return body

    # ── Money in ─────────────────────────────────────────────────────────────

    async def create_transfer_charge(
        self, *, reference: str, amount: Decimal, email: str, metadata: dict
    ) -> dict:
        """Open a one-time bank account for a single payment. The payer
        transfers to it and `charge.success` confirms, keyed by `reference`."""
        expires_at = datetime.now(timezone.utc) + ACCOUNT_LIFETIME
        body = await self._request(
            "POST",
            "/charge",
            json={
                "email": email,
                "amount": to_kobo(amount),
                "currency": "NGN",
                "reference": reference,
                "metadata": metadata,
                "bank_transfer": {
                    "account_expires_at": expires_at.strftime("%Y-%m-%dT%H:%M:%S.000Z")
                },
            },
        )
        data = body.get("data") or {}
        if not data.get("account_number"):
            raise PaystackError(
                502, data.get("message") or "Paystack did not return a bank account"
            )
        return data

    async def verify_transaction(self, reference: str) -> dict:
        body = await self._request("GET", f"/transaction/verify/{quote(reference, safe='')}")
        return body.get("data") or {}

    # ── Money out (expense payouts) ──────────────────────────────────────────

    async def get_banks(self) -> list[dict]:
        banks: dict[str, str] = {}
        per_page = 100
        for page in range(1, 11):
            body = await self._request(
                "GET",
                "/bank",
                params={"currency": "NGN", "perPage": per_page, "page": page},
            )
            rows = body.get("data") or []
            before = len(banks)
            for b in rows:
                if b.get("code") and b.get("name") and b.get("active", True):
                    banks.setdefault(b["code"], b["name"])
            if len(rows) < per_page or len(banks) == before:
                break
        return [
            {"code": code, "name": name}
            for code, name in sorted(banks.items(), key=lambda item: item[1].lower())
        ]

    async def resolve_account(self, account_number: str, bank_code: str) -> dict:
        """Name enquiry, so the treasurer can confirm before money moves."""
        body = await self._request(
            "GET",
            "/bank/resolve",
            params={"account_number": account_number, "bank_code": bank_code},
        )
        return body.get("data") or {}

    async def create_recipient(
        self, *, name: str, account_number: str, bank_code: str
    ) -> str:
        body = await self._request(
            "POST",
            "/transferrecipient",
            json={
                "type": "nuban",
                "name": name,
                "account_number": account_number,
                "bank_code": bank_code,
                "currency": "NGN",
            },
        )
        code = (body.get("data") or {}).get("recipient_code")
        if not code:
            raise PaystackError(400, "Paystack did not accept this bank account")
        return code

    async def initiate_transfer(
        self, *, amount: Decimal, recipient: str, reference: str, reason: str
    ) -> dict:
        body = await self._request(
            "POST",
            "/transfer",
            json={
                "source": "balance",
                "amount": to_kobo(amount),
                "currency": "NGN",
                "recipient": recipient,
                "reference": reference,
                "reason": reason[:100],
            },
        )
        return body.get("data") or {}

    async def verify_transfer(self, reference: str) -> Optional[dict]:
        """The transfer Paystack holds under this reference, or None if it
        never received one."""
        try:
            body = await self._request("GET", f"/transfer/verify/{quote(reference, safe='')}")
        except PaystackError as e:
            if e.status_code == 404:
                return None
            raise
        return body.get("data") or {}

    # ── Webhooks ─────────────────────────────────────────────────────────────

    @classmethod
    def verify_webhook(
        cls, raw_body: bytes, signature: Optional[str], legacy_signature: Optional[str]
    ) -> bool:
        """Paystack is moving from `X-Paystack-Signature` (keyed with the
        secret key) to `Paystack-Signature` (keyed with a webhook signing
        secret) and sends both for now. Prefer the new one once its secret is
        configured. An unset key never verifies anything."""
        if signature and settings.paystack_webhook_secret:
            return cls._verify_signed(raw_body, signature, settings.paystack_webhook_secret)
        if legacy_signature and settings.paystack_secret_key:
            expected = hmac.new(
                settings.paystack_secret_key.encode(), raw_body, hashlib.sha512
            ).hexdigest()
            return hmac.compare_digest(expected.encode(), legacy_signature.encode())
        return False

    @staticmethod
    def _verify_signed(raw_body: bytes, header: str, secret: str) -> bool:
        """Header format: `t=<unix time>,v1=<key id>:<hex>[,v1=…]`, where the
        hex is HMAC-SHA512 of `<t>.<raw body>`."""
        timestamp: Optional[str] = None
        candidates: list[str] = []
        for part in header.split(","):
            key, _, value = part.partition("=")
            key, value = key.strip(), value.strip()
            if key == "t":
                if timestamp is not None or not re.fullmatch(r"[0-9]{1,12}", value):
                    return False
                timestamp = value
            elif key == "v1":
                _, _, digest = value.partition(":")
                if _HEX_SHA512.fullmatch(digest):
                    candidates.append(digest)
        if timestamp is None:
            return False
        if abs(time.time() - int(timestamp)) > SIGNATURE_TOLERANCE_SECONDS:
            return False
        expected = hmac.new(
            secret.encode(), timestamp.encode() + b"." + raw_body, hashlib.sha512
        ).hexdigest()
        return any(hmac.compare_digest(expected, digest) for digest in candidates)


paystack_service = PaystackService()
