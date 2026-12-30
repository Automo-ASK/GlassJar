import hashlib
import hmac
import json
import os

# Test environment must be pinned before app.config is imported; direct env
# vars outrank the .env file in pydantic-settings priority.
os.environ["ENV"] = "test"  # disables the rate limiter (see app/core/rate_limit.py)
os.environ["DATABASE_URL"] = "sqlite://"
os.environ["SECRET_KEY"] = "test-secret-key-0123456789-0123456789"
os.environ["MONNIFY_API_KEY"] = "test-api-key"
os.environ["MONNIFY_SECRET_KEY"] = "test-monnify-secret"
os.environ["MONNIFY_CONTRACT_CODE"] = "0000000000"
os.environ["MONNIFY_BASE_URL"] = "https://sandbox.monnify.com"
os.environ["PAYSTACK_SECRET_KEY"] = "sk_test_unit"
os.environ["PAYSTACK_WEBHOOK_SECRET"] = ""
os.environ["PAYSTACK_BASE_URL"] = "https://api.paystack.co"
os.environ["NVIDIA_API_KEY"] = ""

import pytest
import respx
from fastapi.testclient import TestClient
from httpx import Response

from app.database import Base, engine
from app.main import app
from app.services.monnify import monnify_service

MONNIFY = "https://sandbox.monnify.com"
PAYSTACK = "https://api.paystack.co"


@pytest.fixture(autouse=True)
def _fresh_db():
    Base.metadata.create_all(bind=engine)
    yield
    Base.metadata.drop_all(bind=engine)


@pytest.fixture(autouse=True)
def _fresh_monnify_token():
    monnify_service._token = None
    monnify_service._token_expiry = None


@pytest.fixture
def client():
    return TestClient(app)


@pytest.fixture(autouse=True)
def _monnify_defaults():
    """create_community fires a reserved-account call automatically now, so
    every test that creates a community (almost all of them) needs Monnify's
    login + reserved-account endpoints mocked, not just tests that opt into
    `monnify_mock`. Calling `.mock(...)` again on the same route (as
    `monnify_mock` users may do to override the reserved-account response)
    updates this same route rather than creating a conflicting one."""
    with respx.mock(assert_all_called=False) as mock:
        mock.post(f"{MONNIFY}/api/v1/auth/login").mock(
            return_value=Response(
                200, json={"responseBody": {"accessToken": "test-token"}}
            )
        )
        mock.post(f"{MONNIFY}/api/v2/bank-transfer/reserved-accounts").mock(
            return_value=Response(
                200,
                json={
                    "responseBody": {
                        "accounts": [
                            {"accountNumber": "0000000000", "bankName": "Test Bank"}
                        ],
                        "accountName": "Test Community",
                        "status": "ACTIVE",
                    }
                },
            )
        )
        yield mock


@pytest.fixture
def monnify_mock(_monnify_defaults):
    return _monnify_defaults


def paystack_ok(data, status_code=200):
    return Response(status_code, json={"status": True, "message": "ok", "data": data})


@pytest.fixture
def paystack(_monnify_defaults):
    """Paystack with bank-transfer charges working. Tests override the rest."""
    _monnify_defaults.post(f"{PAYSTACK}/charge").mock(
        return_value=paystack_ok(
            {
                "status": "pending_bank_transfer",
                "account_name": "PAYSTACK CHECKOUT",
                "account_number": "9912345678",
                "bank": {"slug": "test-bank", "name": "Test MFB", "id": 24},
                "account_expires_at": "2099-01-01T00:00:00.000Z",
            }
        )
    )
    return _monnify_defaults


# ── Helpers ───────────────────────────────────────────────────────────────────

def register(client, email="rep@example.com", full_name="Class Rep") -> dict:
    resp = client.post(
        "/auth/register",
        json={"email": email, "password": "password123", "full_name": full_name},
    )
    assert resp.status_code == 201, resp.text
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def create_community(client, headers, name="CSC 101") -> dict:
    resp = client.post("/communities", json={"name": name}, headers=headers)
    assert resp.status_code == 201, resp.text
    return resp.json()


def add_roster(client, headers, community_id, names) -> list[dict]:
    resp = client.post(
        f"/communities/{community_id}/members/bulk",
        json={"members": [{"display_name": n} for n in names]},
        headers=headers,
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def create_collection(client, headers, community_id, amount=1000, **kwargs) -> dict:
    payload = {"title": "Departmental Dues", "amount_per_member": amount, **kwargs}
    resp = client.post(
        f"/communities/{community_id}/collections", json=payload, headers=headers
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def get_members(client, headers, community_id) -> list[dict]:
    resp = client.get(f"/communities/{community_id}/members", headers=headers)
    assert resp.status_code == 200, resp.text
    return resp.json()


def get_entries(client, headers, collection_id) -> list[dict]:
    resp = client.get(f"/collections/{collection_id}", headers=headers)
    assert resp.status_code == 200, resp.text
    return resp.json()["entries"]


def get_balance(client, headers, community_id) -> float:
    resp = client.get(f"/communities/{community_id}/ledger", headers=headers)
    assert resp.status_code == 200, resp.text
    return resp.json()["balance"]


def mark_paid(client, headers, collection_id, entry_id, channel="manual_cash", note=None):
    resp = client.post(
        f"/collections/{collection_id}/entries/{entry_id}/mark-paid",
        json={"channel": channel, "note": note},
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


def paystack_webhook(client, event, data, signature=None):
    raw = json.dumps({"event": event, "data": data}).encode()
    if signature is None:
        signature = hmac.new(b"sk_test_unit", raw, hashlib.sha512).hexdigest()
    return client.post(
        "/webhooks/paystack", content=raw, headers={"x-paystack-signature": signature}
    )


def charge(reference, naira, id=1, **extra) -> dict:
    return {
        "id": id,
        "reference": reference,
        "status": "success",
        "amount": round(naira * 100),
        "currency": "NGN",
        **extra,
    }
