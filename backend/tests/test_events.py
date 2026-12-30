"""Events and ticketing: buying, holds, webhooks, check-in, refunds, withdrawals."""

import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from httpx import ConnectError, ReadTimeout, Response

from app.database import SessionLocal
from app.models import Payment, TicketOrder
from app.services.paystack import amount_with_fee
from tests.conftest import (
    PAYSTACK,
    charge,
    create_collection,
    create_community,
    get_balance,
    paystack_ok,
    paystack_webhook,
    register,
)
from tests.test_expenses import mock_lookup, mock_transfers, transfer_event

BANK = {
    "destination_bank_name": "Wema Bank",
    "destination_bank_code": "035",
    "destination_account_number": "0123456789",
    "destination_account_name": "ADA OBI",
}


def balance(client, headers, event):
    return client.get(f"/events/{event['id']}", headers=headers).json()["balance"]


def in_days(n):
    return (datetime.now(timezone.utc) + timedelta(days=n)).isoformat()


def make_event(client, headers, types=None, **kwargs) -> dict:
    body = {
        "title": "Freshers Night",
        "venue": "Main Auditorium",
        "starts_at": in_days(7),
        "ticket_types": types or [{"name": "Regular", "price": 1000, "quantity": 5}],
        **kwargs,
    }
    resp = client.post("/events", json=body, headers=headers)
    assert resp.status_code == 201, resp.text
    return resp.json()


def order(client, event, quantity=1, type_index=0, **kwargs):
    return client.post(
        f"/public/events/{event['share_token']}/orders",
        json={
            "ticket_type_id": event["ticket_types"][type_index]["id"],
            "quantity": quantity,
            "buyer_name": "Ada Obi",
            "buyer_email": "ada@example.com",
            **kwargs,
        },
    )


def reference_for(order_token):
    with SessionLocal() as db:
        return (
            db.query(Payment.payment_reference)
            .join(TicketOrder, Payment.ticket_order_id == TicketOrder.id)
            .filter(TicketOrder.order_token == order_token)
            .scalar()
        )


def pay(client, order_token, amount, charge_id="chg_1"):
    resp = paystack_webhook(
        client, "charge.success", charge(reference_for(order_token), amount, id=charge_id)
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["status"]


def expire_hold(order_token):
    with SessionLocal() as db:
        row = db.query(TicketOrder).filter(TicketOrder.order_token == order_token).one()
        row.hold_expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
        db.commit()


def fetch_order(client, token):
    resp = client.get(f"/public/orders/{token}")
    assert resp.status_code == 200, resp.text
    return resp.json()


def check_in(client, headers, event, code):
    return client.post(
        f"/events/{event['id']}/check-in", json={"code": code}, headers=headers
    )


@pytest.fixture
def rep(client):
    return register(client)


# ── Creating ──────────────────────────────────────────────────────────────────

def test_only_the_creator_can_manage_an_event(client, rep, paystack):
    event = make_event(client, rep)
    assert event["organiser_name"] == "Class Rep"
    order(client, event)
    other = register(client, "other@example.com", "Other Person")
    base = f"/events/{event['id']}"
    account = {**BANK, "amount": 1}
    attempts = [
        ("GET", base, None),
        ("PUT", base, edit_body(event)),
        ("PATCH", f"{base}/status", {"status": "cancelled"}),
        ("GET", f"{base}/orders", None),
        ("POST", f"{base}/orders/1/issue", None),
        ("POST", f"{base}/orders/1/refund", {}),
        ("POST", f"{base}/check-in", {"code": "ABC"}),
        ("GET", f"{base}/payouts", None),
        ("POST", f"{base}/payouts", account),
        ("POST", f"{base}/payouts/1/retry", None),
        ("POST", "/payments/1/sync", None),
    ]
    for method, url, body in attempts:
        assert client.request(method, url, json=body, headers=other).status_code == 404, url
        assert client.request(method, url, json=body).status_code == 401, url
    assert client.get("/events", headers=other).json() == []
    assert client.get("/events").status_code == 401
    assert [e["id"] for e in client.get("/events", headers=rep).json()] == [event["id"]]


def test_buying_needs_no_account(client, rep, paystack):
    """No Authorization header anywhere in the buyer's journey."""
    event = make_event(client, rep, organiser_name="Unilag Socials")
    page = client.get(f"/public/events/{event['share_token']}").json()
    assert page["organiser_name"] == "Unilag Socials"
    token = order(client, event).json()["order_token"]
    assert pay(client, token, 1016) == "ok"
    done = fetch_order(client, token)
    assert done["organiser_name"] == "Unilag Socials" and len(done["tickets"]) == 1


@pytest.mark.parametrize(
    "override",
    [
        {"starts_at": in_days(-1)},
        {"starts_at": "2099-01-01T19:00:00"},  # no timezone
        {"ends_at": in_days(1)},  # before starts_at
        {"ticket_types": []},
        {"ticket_types": [{"name": "A", "price": -1, "quantity": 1}]},
        {"ticket_types": [{"name": "A", "price": 1, "quantity": 0}]},
        {
            "ticket_types": [
                {"name": "VIP", "price": 1, "quantity": 1},
                {"name": "vip", "price": 2, "quantity": 1},
            ]
        },
        {"capacity": 0},
        {"title": "   "},
    ],
)
def test_create_validation(client, rep, override):
    body = {
        "title": "X", "venue": "Y", "starts_at": in_days(7),
        "ticket_types": [{"name": "Regular", "price": 100, "quantity": 5}],
        **override,
    }
    resp = client.post("/events", json=body, headers=rep)
    assert resp.status_code == 422


# ── Free tickets ──────────────────────────────────────────────────────────────

def test_free_order_issues_tickets_at_once(client, rep):
    event = make_event(client, rep, [{"name": "Free", "price": 0, "quantity": 5}]
    )
    resp = order(client, event, quantity=2)
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["status"] == "confirmed"
    assert len({t["code"] for t in body["tickets"]}) == 2
    assert body["va_account_number"] is None
    assert balance(client, rep, event) == 0

    public = client.get(f"/public/events/{event['share_token']}").json()
    assert public["ticket_types"][0]["remaining"] == 3


# ── Paid tickets ──────────────────────────────────────────────────────────────

def test_paid_order_issues_tickets_only_after_webhook(client, rep, paystack):
    event = make_event(client, rep)
    placed = order(client, event, quantity=2).json()
    assert placed["status"] == "pending"
    assert placed["tickets"] == []
    assert placed["va_account_number"] == "9912345678"
    assert placed["va_amount"] == 2031  # 2,000 + the fee
    assert placed["amount"] == 2000

    assert pay(client, placed["order_token"], 2031) == "ok"

    done = fetch_order(client, placed["order_token"])
    assert done["status"] == "confirmed"
    assert len(done["tickets"]) == 2
    assert done["va_account_number"] is None
    assert balance(client, rep, event) == 2000

    stats = client.get(f"/events/{event['id']}", headers=rep).json()
    assert (stats["tickets_sold"], stats["revenue"]) == (2, 2000)
    assert stats["ticket_types"][0]["remaining"] == 3


def test_repeat_webhooks_do_not_issue_or_credit_twice(client, rep, paystack):
    event = make_event(client, rep)
    token = order(client, event).json()["order_token"]
    assert pay(client, token, 1016) == "ok"
    assert pay(client, token, 1016) == "duplicate"
    assert pay(client, token, 1016, charge_id="chg_2") == "already_paid"
    assert len(fetch_order(client, token)["tickets"]) == 1
    assert balance(client, rep, event) == 1000


def test_underpayment_issues_nothing(client, rep, paystack):
    event = make_event(client, rep)
    token = order(client, event).json()["order_token"]
    assert pay(client, token, 1000) == "underpaid"
    assert fetch_order(client, token)["tickets"] == []
    assert balance(client, rep, event) == 0


@pytest.mark.parametrize("failure", ["rejected", "unreachable"])
def test_gateway_failure_releases_the_seats(client, rep, paystack, failure):
    from fastapi.testclient import TestClient

    from app.main import app

    route = paystack.post(f"{PAYSTACK}/charge")
    if failure == "rejected":
        route.mock(return_value=Response(500, text="down"))
    else:
        route.mock(side_effect=ConnectError("no route"))
    event = make_event(client, rep)
    quiet = TestClient(app, raise_server_exceptions=False)
    assert order(quiet, event, quantity=5).status_code >= 500
    public = client.get(f"/public/events/{event['share_token']}").json()
    assert public["ticket_types"][0]["remaining"] == 5
    assert client.get(f"/events/{event['id']}/orders", headers=rep).json() == []


# ── Paystack's fee ────────────────────────────────────────────────────────────

def paystack_fee(total):
    """Their published pricing, written out independently of the app's maths."""
    return min(total * Decimal("0.015") + (100 if total >= 2500 else 0), Decimal(2000))


def test_fee_on_top_always_leaves_the_full_price():
    prices = [Decimal(n) for n in range(1, 6000)]
    prices += [Decimal(n) for n in range(120_000, 130_000, 7)]
    prices += [Decimal("0.01"), Decimal("2462.49"), Decimal("2462.50"), Decimal("99999.99")]
    for price in prices:
        total = amount_with_fee(price)
        left = total - paystack_fee(total)
        assert left >= price, price
        # No padding beyond rounding up to a naira. Prices whose total would
        # straddle ₦2,500 have to absorb the ₦100 that starts there.
        assert left < price + 1, price
    assert amount_with_fee(Decimal(0)) == 0
    assert amount_with_fee(Decimal(10_000)) == 10_254
    assert amount_with_fee(Decimal(500_000)) == 502_000


def test_public_page_quotes_exactly_what_is_charged(client, rep, paystack):
    types = [
        {"name": "Regular", "price": 2400, "quantity": 9},
        {"name": "Free", "price": 0, "quantity": 9},
    ]
    event = make_event(client, rep, types)
    public = client.get(f"/public/events/{event['share_token']}").json()
    paid, free = public["ticket_types"]
    assert free["totals"] == [0] * 10
    for n in (1, 2, 3):
        assert order(client, event, quantity=n).json()["va_amount"] == paid["totals"][n - 1]


# ── Inventory ─────────────────────────────────────────────────────────────────

def test_pending_orders_hold_seats_until_they_expire(client, rep, paystack):
    event = make_event(client, rep, [{"name": "VIP", "price": 1000, "quantity": 2}]
    )
    first = order(client, event, quantity=2).json()
    blocked = order(client, event)
    assert blocked.status_code == 409
    assert "sold out" in blocked.json()["detail"]

    expire_hold(first["order_token"])
    view = fetch_order(client, first["order_token"])
    assert view["hold_expired"] is True
    assert view["va_account_number"] is None  # don't invite a late transfer
    assert order(client, event, quantity=2).status_code == 201


def test_event_capacity_caps_all_types_together(client, rep):
    event = make_event(client, rep,
        [
            {"name": "A", "price": 0, "quantity": 10},
            {"name": "B", "price": 0, "quantity": 10},
        ],
        capacity=3,
    )
    assert order(client, event, quantity=2, type_index=0).status_code == 201
    resp = order(client, event, quantity=2, type_index=1)
    assert resp.status_code == 409
    assert "Only 1" in resp.json()["detail"]


def test_order_limits_and_foreign_ticket_type(client, rep):
    free = [{"name": "Free", "price": 0, "quantity": 50}]
    event = make_event(client, rep, free)
    other = make_event(client, rep, free)
    assert order(client, event, quantity=11).status_code == 422
    resp = order(client, event, ticket_type_id=other["ticket_types"][0]["id"])
    assert resp.status_code == 400


# ── Late money ────────────────────────────────────────────────────────────────

def test_late_payment_is_honoured_when_seats_remain(client, rep, paystack):
    event = make_event(client, rep)
    token = order(client, event).json()["order_token"]
    expire_hold(token)
    assert pay(client, token, 1016) == "ok"
    assert fetch_order(client, token)["status"] == "confirmed"


def _late_and_sold_out(client, rep):
    event = make_event(client, rep, [{"name": "VIP", "price": 1000, "quantity": 1}]
    )
    late = order(client, event).json()["order_token"]
    expire_hold(late)
    winner = order(client, event).json()["order_token"]
    assert pay(client, winner, 1016, "chg_w") == "ok"
    assert pay(client, late, 1016, "chg_l") == "ok"
    assert fetch_order(client, late)["status"] == "needs_review"
    # The money is real, so the ledger shows both payments.
    assert balance(client, rep, event) == 2000
    flagged = next(
        o
        for o in client.get(f"/events/{event['id']}/orders", headers=rep).json()
        if o["status"] == "needs_review"
    )
    return event, late, flagged


def test_flagged_order_can_be_issued_anyway(client, rep, paystack):
    event, token, flagged = _late_and_sold_out(client, rep)
    url = f"/events/{event['id']}/orders/{flagged['id']}/issue"
    assert client.post(url, headers=rep).status_code == 200
    assert len(fetch_order(client, token)["tickets"]) == 1
    assert client.post(url, headers=rep).status_code == 409


def test_flagged_order_can_be_refunded(client, rep, paystack):
    event, token, flagged = _late_and_sold_out(client, rep)
    url = f"/events/{event['id']}/orders/{flagged['id']}/refund"
    assert client.post(url, json={"note": "sent back"}, headers=rep).status_code == 200
    assert balance(client, rep, event) == 1000
    assert client.post(url, json={}, headers=rep).status_code == 409
    # A stray extra webhook must not resurrect the refunded payment.
    assert pay(client, token, 1016, "chg_again") == "already_paid"
    assert balance(client, rep, event) == 1000


# ── Refunds of issued tickets ─────────────────────────────────────────────────

def test_refund_voids_tickets_and_frees_the_seat(client, rep, paystack):
    event = make_event(client, rep, [{"name": "VIP", "price": 1000, "quantity": 1}]
    )
    token = order(client, event).json()["order_token"]
    pay(client, token, 1016)
    code = fetch_order(client, token)["tickets"][0]["code"]
    row = client.get(f"/events/{event['id']}/orders", headers=rep).json()[0]
    resp = client.post(
        f"/events/{event['id']}/orders/{row['id']}/refund", json={}, headers=rep
    )
    assert resp.status_code == 200
    assert check_in(client, rep, event, code).json()["result"] == "void"
    stats = client.get(f"/events/{event['id']}", headers=rep).json()
    assert (stats["tickets_sold"], stats["revenue"]) == (0, 0)
    assert order(client, event).status_code == 201


def test_used_ticket_cannot_be_refunded(client, rep, paystack):
    event = make_event(client, rep)
    token = order(client, event, quantity=2).json()["order_token"]
    pay(client, token, 2031)
    codes = [t["code"] for t in fetch_order(client, token)["tickets"]]
    assert check_in(client, rep, event, codes[0]).json()["result"] == "admitted"
    row = client.get(f"/events/{event['id']}/orders", headers=rep).json()[0]
    resp = client.post(
        f"/events/{event['id']}/orders/{row['id']}/refund", json={}, headers=rep
    )
    assert resp.status_code == 409
    # The failed refund must leave the unused ticket working.
    assert check_in(client, rep, event, codes[1]).json()["result"] == "admitted"
    assert balance(client, rep, event) == 2000


# ── Door ──────────────────────────────────────────────────────────────────────

def test_ticket_admits_exactly_once(client, rep):
    free = [{"name": "Free", "price": 0, "quantity": 5}]
    event = make_event(client, rep, free)
    other = make_event(client, rep, free)
    code = order(client, event).json()["tickets"][0]["code"]
    typed = f" {code[:5].lower()}-{code[5:].lower()} "

    assert check_in(client, rep, other, code).json()["result"] == "not_found"
    first = check_in(client, rep, event, typed).json()
    assert first["result"] == "admitted"
    assert first["buyer_name"] == "Ada Obi"
    assert check_in(client, rep, event, code).json()["result"] == "already_used"
    assert client.get(f"/events/{event['id']}", headers=rep).json()["checked_in"] == 1


# ── Editing ───────────────────────────────────────────────────────────────────

def edit_body(event):
    fields = ("title", "description", "venue", "starts_at", "ends_at", "capacity")
    body = {f: event[f] for f in fields}
    body["ticket_types"] = [
        {k: t[k] for k in ("id", "name", "price", "quantity")}
        for t in event["ticket_types"]
    ]
    return body


def edit(client, headers, event, **changes):
    return client.put(
        f"/events/{event['id']}", json={**edit_body(event), **changes}, headers=headers
    )


def test_edit_changes_details_and_ticket_types(client, rep, paystack):
    event = make_event(client, rep,
        [
            {"name": "Regular", "price": 1000, "quantity": 5},
            {"name": "Unwanted", "price": 1, "quantity": 5},
        ],
    )
    old = order(client, event).json()["order_token"]
    regular = event["ticket_types"][0]
    resp = edit(
        client, rep, event, venue="New Hall",
        ticket_types=[
            {"id": regular["id"], "name": "Early", "price": 1500, "quantity": 8},
            {"name": "VIP", "price": 5000, "quantity": 2},
        ],
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["venue"] == "New Hall"
    assert [(t["name"], t["price"], t["quantity"]) for t in body["ticket_types"]] == [
        ("Early", 1500, 8), ("VIP", 5000, 2),
    ]
    # The order placed before the price change still settles at its own price.
    assert pay(client, old, 1016) == "ok"
    assert fetch_order(client, old)["status"] == "confirmed"


def test_edit_cannot_strand_existing_buyers(client, rep):
    event = make_event(client, rep, [{"name": "Free", "price": 0, "quantity": 5}]
    )
    order(client, event, quantity=3)
    free = event["ticket_types"][0]
    assert edit(client, rep, event, capacity=2).status_code == 409
    fewer = [{"id": free["id"], "name": "Free", "price": 0, "quantity": 2}]
    assert edit(client, rep, event, ticket_types=fewer).status_code == 409
    replaced = [{"name": "Other", "price": 0, "quantity": 9}]
    assert edit(client, rep, event, ticket_types=replaced).status_code == 409
    after = client.get(f"/events/{event['id']}", headers=rep).json()
    assert after["ticket_types"][0]["quantity"] == 5
    assert after["capacity"] is None


def test_edit_permissions_and_foreign_types(client, rep):
    event = make_event(client, rep)
    other = make_event(client, rep)
    outsider = register(client, "x@example.com", "X")
    assert edit(client, outsider, event, title="Hacked").status_code == 404
    stolen = [{"id": other["ticket_types"][0]["id"], "name": "A", "price": 1, "quantity": 1}]
    assert edit(client, rep, event, ticket_types=stolen).status_code == 400
    client.patch(f"/events/{event['id']}/status", json={"status": "cancelled"}, headers=rep)
    assert edit(client, rep, event, title="Back on").status_code == 409


# ── Event status ──────────────────────────────────────────────────────────────

def test_closing_stops_sales_but_honours_tickets(client, rep, paystack):
    event = make_event(client, rep)
    token = order(client, event).json()["order_token"]
    url = f"/events/{event['id']}/status"
    assert client.patch(url, json={"status": "closed"}, headers=rep).status_code == 200
    assert order(client, event).status_code == 409
    pay(client, token, 1016)
    code = fetch_order(client, token)["tickets"][0]["code"]
    assert check_in(client, rep, event, code).json()["result"] == "admitted"
    assert client.patch(url, json={"status": "active"}, headers=rep).json()["sales_open"]


def test_cancelled_event_flags_late_money_and_stays_cancelled(
    client, rep, paystack
):
    event = make_event(client, rep)
    token = order(client, event).json()["order_token"]
    url = f"/events/{event['id']}/status"
    client.patch(url, json={"status": "cancelled"}, headers=rep)
    assert client.patch(url, json={"status": "active"}, headers=rep).status_code == 409
    pay(client, token, 1016)
    assert fetch_order(client, token)["status"] == "needs_review"
    flagged = client.get(f"/events/{event['id']}/orders", headers=rep).json()[0]
    issue = client.post(
        f"/events/{event['id']}/orders/{flagged['id']}/issue", headers=rep
    )
    assert issue.status_code == 409
    assert check_in(client, rep, event, "ANY").status_code == 409


# ── Withdrawing ───────────────────────────────────────────────────────────────

def withdraw(client, headers, event, amount):
    return client.post(
        f"/events/{event['id']}/payouts", json={**BANK, "amount": amount}, headers=headers
    )


def sold_event(client, rep, amount=1000):
    event = make_event(client, rep, [{"name": "R", "price": amount, "quantity": 9}])
    token = order(client, event).json()["order_token"]
    assert pay(client, token, int(amount_with_fee(Decimal(amount))), f"c{event['id']}") == "ok"
    return event


def test_withdraw_reserves_the_money_until_it_lands(client, rep, paystack):
    event = sold_event(client, rep)
    route = mock_transfers(paystack, "pending", "pending")
    assert withdraw(client, rep, event, 1001).status_code == 400
    assert withdraw(client, rep, event, 0).status_code == 422
    assert route.call_count == 0

    first = withdraw(client, rep, event, 700)
    assert first.status_code == 201, first.text
    first = first.json()
    assert first["status"] == "pending" and balance(client, rep, event) == 300
    assert withdraw(client, rep, event, 301).status_code == 400
    body = json.loads(route.calls.last.request.content)
    assert body["amount"] == 70000 and body["reference"] == first["payout_reference"]

    assert transfer_event(client, "transfer.success", first) == "ok"
    (seen,) = client.get(f"/events/{event['id']}/payouts", headers=rep).json()
    assert seen["status"] == "paid_out" and seen["paid_out_at"]
    stats = client.get(f"/events/{event['id']}", headers=rep).json()
    assert (stats["revenue"], stats["balance"]) == (1000, 300)

    # The bank sends it back: spendable again, whatever order webhooks come in.
    assert transfer_event(client, "transfer.reversed", first) == "reversed"
    assert balance(client, rep, event) == 1000
    assert transfer_event(client, "transfer.failed", first) == "already_reversed"


def test_events_do_not_share_money(client, rep, paystack):
    rich, poor = sold_event(client, rep, 5000), make_event(client, rep)
    mock_transfers(paystack, "success")
    assert withdraw(client, rep, poor, 1).status_code == 400
    paid = withdraw(client, rep, rich, 5000).json()
    assert paid["status"] == "paid_out" and balance(client, rep, rich) == 0
    # A withdrawal can't be reached through another of your events.
    url = f"/events/{poor['id']}/payouts/{paid['id']}/retry"
    assert client.post(url, headers=rep).status_code == 404


def test_unconfirmed_withdrawal_stays_out_of_the_balance(client, rep, paystack):
    event = sold_event(client, rep)
    route = mock_transfers(paystack, ReadTimeout("slow"), "success")
    payout = withdraw(client, rep, event, 1000).json()
    assert payout["status"] == "failed" and "sent twice" in payout["payout_error"]
    assert balance(client, rep, event) == 0  # it may have gone through
    assert withdraw(client, rep, event, 1000).status_code == 400

    def retry():
        return client.post(
            f"/events/{event['id']}/payouts/{payout['id']}/retry", headers=rep
        )

    mock_lookup(paystack, payout["payout_reference"], "success")
    assert retry().json()["status"] == "paid_out"
    assert route.call_count == 1 and retry().status_code == 409


def test_rejected_withdrawal_frees_the_money_and_retry_rechecks_it(client, rep, paystack):
    event = sold_event(client, rep)
    refused = Response(400, json={"status": False, "message": "Balance too low"})
    mock_transfers(paystack, refused, "success")
    first = withdraw(client, rep, event, 1000).json()
    assert first["payout_error"] == "Balance too low" and balance(client, rep, event) == 1000
    assert withdraw(client, rep, event, 600).json()["status"] == "paid_out"
    # Only 400 is left, so the old 1,000 can't be retried.
    url = f"/events/{event['id']}/payouts/{first['id']}/retry"
    assert client.post(url, headers=rep).status_code == 400
    assert balance(client, rep, event) == 400


# ── Existing payment routes with ticket payments ──────────────────────────────

def test_payment_routes_cope_with_ticket_payments(client, rep, paystack):
    event = make_event(client, rep)
    token = order(client, event).json()["order_token"]
    ref = reference_for(token)
    status = client.get(f"/public/payments/{ref}")
    assert status.status_code == 200
    assert token not in status.text
    form = client.post(f"/public/payments/{ref}/form", json={"values": {}})
    assert form.status_code == 404
    paystack.get(f"{PAYSTACK}/transaction/verify/{ref}").mock(
        return_value=paystack_ok(charge(ref, 1000, status="ongoing"))
    )
    assert client.post("/payments/1/sync", headers=rep).json()["status"] == "not_paid"


def test_buyer_can_check_a_payment_whose_webhook_never_came(client, rep, paystack):
    event = make_event(client, rep)
    token = order(client, event).json()["order_token"]
    ref = reference_for(token)
    route = paystack.get(f"{PAYSTACK}/transaction/verify/{ref}")

    route.mock(side_effect=ConnectError("no route"))
    resp = client.post(f"/public/orders/{token}/sync")
    assert resp.status_code == 200 and resp.json()["status"] == "pending"

    route.mock(return_value=paystack_ok(charge(ref, 1016)))
    resp = client.post(f"/public/orders/{token}/sync")
    assert resp.json()["status"] == "confirmed" and len(resp.json()["tickets"]) == 1
    # The webhook turning up afterwards changes nothing.
    assert pay(client, token, 1016) == "already_paid"
    assert balance(client, rep, event) == 1000


def test_collection_payments_still_reconcile(client, rep, paystack):
    community = create_community(client, rep)
    collection = create_collection(client, rep, community["id"])
    ref = client.post(
        f"/public/collections/{collection['share_token']}/pay",
        json={"redirect_url": "http://x"},
    ).json()["payment_reference"]
    resp = paystack_webhook(client, "charge.success", charge(ref, 1000))
    assert resp.json()["status"] == "ok"
    assert get_balance(client, rep, community["id"]) == 1000


def test_event_list_query_count_is_flat(client, rep):
    from sqlalchemy import event as sa_event

    from app.database import engine

    def count_queries():
        seen = []
        hook = lambda *args: seen.append(args[2])  # noqa: E731
        sa_event.listen(engine, "before_cursor_execute", hook)
        try:
            resp = client.get("/events", headers=rep)
        finally:
            sa_event.remove(engine, "before_cursor_execute", hook)
        assert resp.status_code == 200
        return len(seen)

    make_event(client, rep)
    one = count_queries()
    for _ in range(4):
        make_event(client, rep)
    assert count_queries() == one
