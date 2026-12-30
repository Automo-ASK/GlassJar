import json
import re

from httpx import ReadTimeout, Response

from tests.conftest import (
    PAYSTACK,
    create_collection,
    create_community,
    get_balance,
    get_entries,
    mark_paid,
    paystack_ok,
    paystack_webhook,
    register,
)


def setup_expense_roles(client):
    rep = register(client, "rep@example.com")
    community = create_community(client, rep)

    treasurer = register(client, "t@example.com", "Tres Person")
    client.post(
        "/communities/join",
        json={"invite_code": community["invite_code"]},
        headers=treasurer,
    )
    members = client.get(f"/communities/{community['id']}/members", headers=rep).json()
    target = next(m for m in members if m["display_name"] == "Tres Person")
    resp = client.patch(
        f"/communities/{community['id']}/members/{target['id']}/role",
        json={"role": "treasurer"},
        headers=rep,
    )
    assert resp.status_code == 200, resp.text
    return rep, treasurer, community


def fund_treasury(client, rep, community, amount=1000):
    collection = create_collection(client, rep, community["id"], amount=amount)
    entries = get_entries(client, rep, collection["id"])
    rep_entry = next(e for e in entries if e["display_name"] == "Class Rep")
    mark_paid(client, rep, collection["id"], rep_entry["id"])


def create_expense(client, headers, community_id, amount=800, title="Venue deposit"):
    return client.post(
        f"/communities/{community_id}/expenses",
        json={
            "title": title,
            "amount": amount,
            "category": "logistics",
            "destination_bank_name": "Wema Bank",
            "destination_bank_code": "035",
            "destination_account_number": "1234567890",
            "destination_account_name": "Vendor Co",
        },
        headers=headers,
    )


def mock_transfers(paystack, *replies):
    """Paystack accepting the recipient, then answering each transfer in turn."""
    paystack.post(f"{PAYSTACK}/transferrecipient").mock(
        return_value=paystack_ok({"recipient_code": "RCP_1"}, 201)
    )
    route = paystack.post(f"{PAYSTACK}/transfer")
    route.mock(
        side_effect=[
            paystack_ok({"id": 7, "status": r}) if isinstance(r, str) else r for r in replies
        ]
    )
    return route


def mock_lookup(paystack, reference, status):
    paystack.get(f"{PAYSTACK}/transfer/verify/{reference}").mock(
        return_value=paystack_ok({"id": 7, "reference": reference, "status": status})
        if status
        else Response(404, json={"status": False, "message": "Transfer not found"})
    )


def retry(client, headers, expense):
    return client.post(f"/expenses/{expense['id']}/retry-payout", headers=headers)


def transfer_event(client, event, expense, id=7):
    return paystack_webhook(
        client, event, {"id": id, "reference": expense["payout_reference"], "amount": 1}
    ).json()["status"]


def funded(client):
    rep, treasurer, community = setup_expense_roles(client)
    fund_treasury(client, rep, community, amount=1000)
    return rep, treasurer, community


def test_expense_creation_requires_manager_role(client, paystack):
    rep, treasurer, community = setup_expense_roles(client)
    fund_treasury(client, rep, community)
    mock_transfers(paystack, "success", "success")
    assert create_expense(client, treasurer, community["id"]).status_code == 201
    assert create_expense(client, rep, community["id"]).status_code == 201

    plain = register(client, "m@example.com", "Plain Member")
    client.post(
        "/communities/join",
        json={"invite_code": community["invite_code"]},
        headers=plain,
    )
    assert create_expense(client, plain, community["id"]).status_code == 403


def test_payout_is_sent_then_confirmed_by_webhook(client, paystack):
    rep, treasurer, community = funded(client)
    route = mock_transfers(paystack, "pending")
    expense = create_expense(client, treasurer, community["id"], amount=800).json()
    assert expense["status"] == "pending"
    assert get_balance(client, rep, community["id"]) == 1000.0  # not debited yet

    body = json.loads(route.calls.last.request.content)
    assert body["amount"] == 80000 and body["recipient"] == "RCP_1"
    assert re.fullmatch(r"[a-z0-9_-]{16,50}", body["reference"])
    assert body["reference"] == expense["payout_reference"]

    assert transfer_event(client, "transfer.success", expense) == "ok"
    assert transfer_event(client, "transfer.success", expense) == "duplicate"
    (expense,) = client.get(f"/communities/{community['id']}/expenses", headers=rep).json()
    assert expense["status"] == "paid_out" and expense["paid_out_at"]
    assert expense["manual_payout"] is False
    assert get_balance(client, rep, community["id"]) == 200.0


def test_payout_failed_by_webhook_can_be_sent_again(client, paystack):
    rep, treasurer, community = funded(client)
    route = mock_transfers(paystack, "pending", "success")
    first = create_expense(client, treasurer, community["id"], amount=400).json()
    assert transfer_event(client, "transfer.failed", first) == "ok"
    mock_lookup(paystack, first["payout_reference"], "failed")
    second = retry(client, treasurer, first).json()
    assert second["status"] == "paid_out"
    assert second["payout_reference"] != first["payout_reference"]
    assert route.call_count == 2
    assert get_balance(client, rep, community["id"]) == 600.0


def test_returned_payout_goes_back_to_the_treasury(client, paystack):
    rep, treasurer, community = funded(client)
    mock_transfers(paystack, "success")
    expense = create_expense(client, treasurer, community["id"], amount=400).json()
    assert get_balance(client, rep, community["id"]) == 600.0

    assert transfer_event(client, "transfer.reversed", expense) == "reversed"
    assert transfer_event(client, "transfer.reversed", expense) == "duplicate"
    (seen,) = client.get(f"/communities/{community['id']}/expenses", headers=rep).json()
    assert seen["status"] == "failed" and "back in the treasury" in seen["payout_error"]
    assert get_balance(client, rep, community["id"]) == 1000.0
    # One expense is one ledger debit, so it can't be paid a second time.
    assert retry(client, treasurer, expense).status_code == 409
    manual = client.post(
        f"/expenses/{expense['id']}/mark-paid-manually",
        json={"payout_reference": "X"},
        headers=treasurer,
    )
    assert manual.status_code == 409


def test_create_expense_insufficient_balance_never_calls_gateway(client, paystack):
    rep, treasurer, community = setup_expense_roles(client)
    # No funding — treasury balance is 0.
    resp = create_expense(client, treasurer, community["id"], amount=500)
    assert resp.status_code == 201, resp.text
    assert resp.json()["status"] == "failed"
    assert get_balance(client, rep, community["id"]) == 0.0


def test_payout_held_for_otp_is_never_sent_twice(client, paystack):
    rep, treasurer, community = funded(client)
    route = mock_transfers(paystack, "otp")
    expense = create_expense(client, treasurer, community["id"], amount=500).json()
    assert expense["status"] == "awaiting_otp"
    assert "Paystack dashboard" in expense["payout_error"]

    mock_lookup(paystack, expense["payout_reference"], "otp")
    assert retry(client, treasurer, expense).json()["status"] == "awaiting_otp"
    mock_lookup(paystack, expense["payout_reference"], "success")
    assert retry(client, treasurer, expense).json()["status"] == "paid_out"
    assert route.call_count == 1
    assert get_balance(client, rep, community["id"]) == 500.0


def test_timeout_does_not_pay_twice(client, paystack):
    """The transfer went through but the reply was lost."""
    rep, treasurer, community = funded(client)
    route = mock_transfers(paystack, ReadTimeout("slow"))
    expense = create_expense(client, treasurer, community["id"], amount=400).json()
    assert expense["status"] == "failed" and "sent twice" in expense["payout_error"]

    lookup = paystack.get(f"{PAYSTACK}/transfer/verify/{expense['payout_reference']}")
    lookup.mock(side_effect=ReadTimeout("still slow"))
    assert retry(client, treasurer, expense).status_code == 502
    mock_lookup(paystack, expense["payout_reference"], "success")
    assert retry(client, treasurer, expense).json()["status"] == "paid_out"
    assert route.call_count == 1
    assert retry(client, treasurer, expense).status_code == 409
    assert get_balance(client, rep, community["id"]) == 600.0


def test_retry_reuses_the_reference_when_paystack_never_got_it(client, paystack):
    rep, treasurer, community = funded(client)
    mock_transfers(paystack, Response(400, json={"status": False, "message": "Balance too low"}), "success")
    first = create_expense(client, treasurer, community["id"], amount=400).json()
    assert first["status"] == "failed" and first["payout_error"] == "Balance too low"
    mock_lookup(paystack, first["payout_reference"], None)
    second = retry(client, treasurer, first).json()
    assert second["status"] == "paid_out"
    assert second["payout_reference"] == first["payout_reference"]


def test_bad_bank_account_fails_before_any_transfer(client, paystack):
    _, treasurer, community = funded(client)
    route = mock_transfers(paystack, "success")
    paystack.post(f"{PAYSTACK}/transferrecipient").mock(
        return_value=Response(400, json={"status": False, "message": "Account number is invalid"})
    )
    expense = create_expense(client, treasurer, community["id"], amount=100).json()
    assert expense["status"] == "failed" and expense["payout_error"] == "Account number is invalid"
    assert route.call_count == 0


def test_mark_paid_manually_fallback(client, paystack):
    rep, treasurer, community = setup_expense_roles(client)
    fund_treasury(client, rep, community, amount=1000)
    mock_transfers(paystack, Response(400, json={"status": False, "message": "not enabled"}))
    expense = create_expense(client, treasurer, community["id"], amount=300).json()
    assert expense["status"] == "failed"

    resp = client.post(
        f"/expenses/{expense['id']}/mark-paid-manually",
        json={"payout_reference": "TRF-MANUAL-1"},
        headers=treasurer,
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "paid_out"
    assert body["manual_payout"] is True
    assert body["payout_reference"] == "TRF-MANUAL-1"
    assert get_balance(client, rep, community["id"]) == 700.0


def test_ledger_pagination(client, paystack):
    rep, treasurer, community = setup_expense_roles(client)
    fund_treasury(client, rep, community, amount=1000)
    mock_transfers(paystack, "success")

    create_expense(client, treasurer, community["id"], amount=300)

    resp = client.get(
        f"/communities/{community['id']}/ledger?skip=0&limit=1", headers=rep
    )
    body = resp.json()
    assert body["total"] == 2
    assert len(body["entries"]) == 1
    assert body["balance"] == 700.0
