"""Paying a collection through Paystack: accounts, webhooks, signatures, sync."""

import hashlib
import hmac
import json
import time
from datetime import datetime, timedelta, timezone

import pytest
from httpx import ConnectError, Response

from app.config import settings
from app.database import SessionLocal
from app.models import Payment
from tests.conftest import (
    MONNIFY,
    PAYSTACK,
    charge,
    create_collection,
    create_community,
    get_balance,
    get_entries,
    paystack_ok,
    paystack_webhook,
    register,
)


def mock_verify(paystack, reference, amount=1000, **extra):
    paystack.get(f"{PAYSTACK}/transaction/verify/{reference}").mock(
        return_value=paystack_ok(charge(reference, amount, **extra))
    )


def start_payment(client, rep, collection):
    resp = client.post(
        f"/collections/{collection['id']}/pay",
        json={"redirect_url": "http://localhost:3000/payment-return"},
        headers=rep,
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def setup_paying_member(client, amount=1000):
    rep = register(client)
    community = create_community(client, rep)
    collection = create_collection(client, rep, community["id"], amount=amount)
    return rep, community, collection, start_payment(client, rep, collection)


def test_member_pay_opens_a_bank_account_for_the_exact_amount(client, paystack):
    _, _, _, pay = setup_paying_member(client, amount=1050.5)
    assert pay["va_account_number"] == "9912345678"
    assert pay["va_bank_name"] == "Test MFB"
    assert pay["va_amount"] == 1050.5
    request = next(c.request for c in paystack.calls if c.request.url.path == "/charge")
    assert request.headers["authorization"] == "Bearer sk_test_unit"
    body = json.loads(request.content)
    assert body["amount"] == 105050  # kobo
    assert body["reference"] == pay["payment_reference"]
    expires = datetime.fromisoformat(
        body["bank_transfer"]["account_expires_at"].replace("Z", "+00:00")
    )
    assert timedelta(minutes=28) < expires - datetime.now(timezone.utc) <= timedelta(minutes=30)


def test_pay_reuses_a_live_account_but_not_a_dead_one(client, paystack):
    rep, _, collection, first = setup_paying_member(client)
    assert start_payment(client, rep, collection)["payment_reference"] == first["payment_reference"]

    with SessionLocal() as db:
        db.query(Payment).one().va_expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
        db.commit()
    assert start_payment(client, rep, collection)["payment_reference"] != first["payment_reference"]


@pytest.mark.parametrize(
    "reply",
    [
        Response(400, json={"status": False, "message": "Channel not enabled"}),
        Response(200, json={"status": True, "data": {"status": "failed"}}),
        Response(502, text="<html>bad gateway</html>"),
    ],
)
def test_gateway_refusal_is_reported(client, paystack, reply):
    paystack.post(f"{PAYSTACK}/charge").mock(return_value=reply)
    rep = register(client)
    community = create_community(client, rep)
    collection = create_collection(client, rep, community["id"])
    resp = client.post(
        f"/collections/{collection['id']}/pay", json={"redirect_url": "x"}, headers=rep
    )
    assert resp.status_code == 502
    assert "<html>" not in resp.text


# ── Webhooks ──────────────────────────────────────────────────────────────────

def test_webhook_reconciles_payment_once(client, paystack):
    rep, community, collection, pay = setup_paying_member(client)
    data = charge(pay["payment_reference"], 1000)
    assert paystack_webhook(client, "charge.success", data).json()["status"] == "ok"
    assert paystack_webhook(client, "charge.success", data).json()["status"] == "duplicate"

    (entry,) = get_entries(client, rep, collection["id"])
    assert entry["status"] == "paid" and entry["paid_at"] is not None
    ledger = client.get(f"/communities/{community['id']}/ledger", headers=rep).json()
    assert ledger["total"] == 1 and ledger["balance"] == 1000.0
    me = client.get(f"/collections/{collection['id']}/payments/me", headers=rep)
    assert me.json()["status"] == "paid"


@pytest.mark.parametrize(
    "change",
    [{"amount": 99999}, {"amount": 1000}, {"currency": "GHS"}, {"status": "failed"}],
)
def test_webhook_wrong_money_not_reconciled(client, paystack, change):
    """amount=1000 is the kobo/naira mix-up: 1,000 kobo is only 10 naira."""
    rep, community, collection, pay = setup_paying_member(client)
    data = {**charge(pay["payment_reference"], 1000), **change}
    assert paystack_webhook(client, "charge.success", data).json()["status"] in (
        "underpaid", "not_paid",
    )
    (entry,) = get_entries(client, rep, collection["id"])
    assert entry["status"] == "pending"
    assert get_balance(client, rep, community["id"]) == 0.0


def test_webhook_ignores_what_it_does_not_know(client, paystack):
    assert paystack_webhook(client, "charge.success", charge("nope", 5)).json()["status"] == "ignored"
    assert paystack_webhook(
        client, "bank.transfer.rejected", {"bank_transfer": {"amount": "3"}}
    ).json()["status"] == "ignored"
    assert paystack_webhook(client, "charge.success", None).json()["status"] == "ignored"


def test_webhook_signatures(client, paystack, monkeypatch):
    rep, community, _, pay = setup_paying_member(client)
    raw = json.dumps(
        {"event": "charge.success", "data": charge(pay["payment_reference"], 1000)}
    ).encode()

    def mac(key, body=raw):
        return hmac.new(key.encode(), body, hashlib.sha512).hexdigest()

    def signed(key, age=0):
        t = str(int(time.time()) - age)
        return f"t={t},v1=whk_1:{mac(key, t.encode() + b'.' + raw)}"

    def send(**headers):
        headers = {k.replace("_", "-"): v for k, v in headers.items()}
        return client.post("/webhooks/paystack", content=raw, headers=headers).status_code

    good_old = mac("sk_test_unit")
    assert send() == 400
    assert send(x_paystack_signature="deadbeef") == 400
    assert send(x_paystack_signature=mac("")) == 400
    # New header before its secret is configured: nothing to check it against.
    assert send(paystack_signature=signed("whsec_1")) == 400

    monkeypatch.setattr(settings, "paystack_webhook_secret", "whsec_1")
    assert send(paystack_signature=signed("wrong"), x_paystack_signature=good_old) == 400
    assert send(paystack_signature=signed("whsec_1", age=3600)) == 400
    assert send(paystack_signature="t=1,t=2,v1=a:b") == 400
    assert get_balance(client, rep, community["id"]) == 0.0
    assert send(paystack_signature=signed("whsec_1")) == 200
    assert get_balance(client, rep, community["id"]) == 1000.0
    assert send(x_paystack_signature=good_old) == 200

    # With no keys at all, a signature made with an empty key must not pass.
    monkeypatch.setattr(settings, "paystack_webhook_secret", "")
    monkeypatch.setattr(settings, "paystack_secret_key", "")
    assert send(x_paystack_signature=mac("")) == 400


# ── Sync ──────────────────────────────────────────────────────────────────────

def test_admin_sync_reconciles(client, paystack):
    rep, community, _, pay = setup_paying_member(client)
    with SessionLocal() as db:
        payment_id = db.query(Payment.id).scalar()

    def sync():
        return client.post(f"/payments/{payment_id}/sync", headers=rep).json()["status"]

    route = paystack.get(f"{PAYSTACK}/transaction/verify/{pay['payment_reference']}")
    route.mock(side_effect=ConnectError("no route"))
    assert sync() == "check_failed"
    route.mock(return_value=Response(400, json={"status": False, "message": "not found"}))
    assert sync() == "not_paid"
    mock_verify(paystack, pay["payment_reference"])
    assert sync() == "reconciled"
    assert sync() == "already_paid"
    assert get_balance(client, rep, community["id"]) == 1000.0


# ── Banks ─────────────────────────────────────────────────────────────────────

def test_bank_list_and_account_lookup(client, paystack, monkeypatch):
    from app.routers import meta

    monkeypatch.setattr(meta, "_banks_cache", {"at": None, "data": None})
    rep = register(client)
    banks = paystack.get(url__startswith=f"{PAYSTACK}/bank?")
    banks.mock(return_value=Response(500, text="down"))
    assert client.get("/meta/banks", headers=rep).status_code == 502
    banks.mock(
        return_value=paystack_ok(
            [
                {"code": "057", "name": "Zenith Bank", "active": True},
                {"code": "044", "name": "Access Bank", "active": True},
                {"code": "044", "name": "Access Bank (Diamond)", "active": True},
                {"code": "030", "name": "Heritage Bank", "active": False},
            ]
        )
    )
    assert client.get("/meta/banks", headers=rep).json() == [
        {"code": "044", "name": "Access Bank"},
        {"code": "057", "name": "Zenith Bank"},
    ]
    lookup = paystack.get(url__startswith=f"{PAYSTACK}/bank/resolve")
    lookup.mock(return_value=paystack_ok({"account_number": "0022728151", "account_name": "WES GIBBONS"}))
    url = "/meta/banks/resolve?account_number=0022728151&bank_code=057"
    assert client.get(url, headers=rep).json()["account_name"] == "WES GIBBONS"
    lookup.mock(return_value=Response(422, json={"status": False, "message": "Could not resolve account name"}))
    assert client.get(url, headers=rep).status_code == 502


# ── Community reserved accounts (Monnify) ─────────────────────────────────────

def _mock_reserved_account(monnify_mock, account_number="1234567890", bank_name="Wema Bank", status="ACTIVE"):
    monnify_mock.post(f"{MONNIFY}/api/v2/bank-transfer/reserved-accounts").mock(
        return_value=Response(
            200,
            json={
                "responseBody": {
                    "accounts": [
                        {"accountNumber": account_number, "bankName": bank_name}
                    ],
                    "accountName": "CSC 101",
                    "status": status,
                }
            },
        )
    )


def test_community_creation_auto_creates_reserved_account(client, monnify_mock):
    _mock_reserved_account(monnify_mock)
    rep = register(client)
    community = create_community(client, rep)

    assert community["reserved_account"]["status"] == "active"
    assert community["reserved_account"]["account_number"] == "1234567890"


def test_reserved_account_creation_failure_does_not_block_community(client, monnify_mock):
    monnify_mock.post(f"{MONNIFY}/api/v2/bank-transfer/reserved-accounts").mock(
        return_value=Response(500, json={"responseMessage": "nope"})
    )
    rep = register(client)
    community = create_community(client, rep)
    assert community["reserved_account"]["status"] == "failed"

    resp = client.get(f"/communities/{community['id']}/reserved-account", headers=rep)
    assert resp.status_code == 200
    assert resp.json()["status"] == "failed"

    # Admin can retry once Monnify is reachable again.
    _mock_reserved_account(monnify_mock)
    resp = client.post(f"/communities/{community['id']}/reserved-account", headers=rep)
    assert resp.status_code == 201, resp.text
    assert resp.json()["status"] == "active"
