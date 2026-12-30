"""Sending money out through Paystack without ever paying twice.

Shared by community expenses and event withdrawals. Both store the same payout
columns; a `PayoutKind` says what to do when one is paid, fails or comes back.
"""

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable
from uuid import uuid4

from sqlalchemy.orm import Session

from app.core.errors import ConflictError, GatewayError
from app.models import ExpenseStatus
from app.services.paystack import PaystackError, paystack_service

# Paystack transfer statuses that mean the money definitely did not go, so a
# fresh transfer is safe. Any status we don't recognise counts as in flight.
DEAD_STATUSES = {"failed", "reversed", "abandoned", "blocked", "rejected"}

OTP_MESSAGE = (
    "Paystack is holding this transfer until someone approves it. Approve it on "
    "the Paystack dashboard, or turn off transfer OTP there so payouts go out "
    "by themselves."
)
UNKNOWN_MESSAGE = (
    "We couldn't confirm whether Paystack received this transfer. Retrying "
    "checks with Paystack first, so it won't be sent twice."
)


@dataclass(frozen=True)
class PayoutKind:
    model: Any
    # Marks which references are ours. Paystack wants 16-50 characters:
    # lowercase letters, digits, "-" and "_".
    prefix: str
    # Raises if a payout can't be retried. Runs under the payout's row lock.
    check_retry: Callable[[Session, Any], None]
    on_paid: Callable[[Session, int, Any], None]
    on_reversed: Callable[[Session, Any], None]
    # (row, outcome_unknown): the transfer failed, or may have.
    on_failed: Callable[[Any, bool], None] = lambda row, outcome_unknown: None

    def new_reference(self, row) -> str:
        return f"{self.prefix}{row.id}-{uuid4().hex[:16]}"


def lock(db: Session, kind: PayoutKind, row_id: int):
    """Row lock. Never hold it across an `await`: a second request waiting on
    the lock would block the event loop the first one needs to finish."""
    return (
        db.query(kind.model)
        .filter(kind.model.id == row_id)
        .populate_existing()
        .with_for_update()
        .one()
    )


def _failure_reason(data: dict) -> str:
    # `gateway_response` and `failures` are often null; `reason` is our own text.
    detail = data.get("gateway_response") or data.get("failures")
    if isinstance(detail, str):
        return f"Transfer failed: {detail}"[:300]
    return f"Transfer failed (status: {data.get('status') or 'unknown'})"


def _apply(db: Session, kind: PayoutKind, actor_user_id: int, row, data: dict) -> None:
    """Move a locked, unpaid payout to match what Paystack says about its
    transfer. Stages changes only; the caller commits."""
    status = str(data.get("status") or "").lower()
    row.raw_payout_payload = data
    if status == "success":
        row.status = ExpenseStatus.PAID_OUT
        row.payout_error = None
        row.paid_out_at = datetime.now(timezone.utc)
        row.paid_out_by = actor_user_id
        kind.on_paid(db, actor_user_id, row)
    elif status == "otp":
        row.status = ExpenseStatus.AWAITING_OTP
        row.payout_error = OTP_MESSAGE
    elif status in DEAD_STATUSES:
        row.status = ExpenseStatus.FAILED
        row.payout_error = _failure_reason(data)
        kind.on_failed(row, False)
    else:
        row.status = ExpenseStatus.PENDING
        row.payout_error = None


def _settle(
    db: Session, kind: PayoutKind, actor_user_id: int, row_id: int, reference: str, data: dict
):
    """Record a transfer result, unless the webhook got there first."""
    row = lock(db, kind, row_id)
    if row.status != ExpenseStatus.PAID_OUT and row.payout_reference == reference:
        _apply(db, kind, actor_user_id, row, data)
    db.commit()
    db.refresh(row)
    return row


def _fail(
    db: Session,
    kind: PayoutKind,
    row_id: int,
    reference: str,
    message: str,
    outcome_unknown: bool = False,
):
    row = lock(db, kind, row_id)
    if row.status != ExpenseStatus.PAID_OUT and row.payout_reference == reference:
        row.status = ExpenseStatus.FAILED
        row.payout_error = message[:300]
        row.raw_payout_payload = {"error": message}
        kind.on_failed(row, outcome_unknown)
    db.commit()
    db.refresh(row)
    return row


async def send(db: Session, kind: PayoutKind, actor_user_id: int, row, reference: str = ""):
    """Send the money for a payout this request has already claimed as
    PENDING. A gateway problem marks it FAILED rather than raising: the payout
    itself is safely recorded and can be retried."""
    reference = reference or kind.new_reference(row)
    # Saved before the call so a fast webhook, or a retry after a timeout,
    # can match the transfer to this payout.
    row.payout_reference = reference
    row.payout_error = None
    db.commit()
    row_id = row.id

    try:
        recipient = await paystack_service.create_recipient(
            name=row.destination_account_name,
            account_number=row.destination_account_number,
            bank_code=row.destination_bank_code,
        )
    except PaystackError as e:
        return _fail(db, kind, row_id, reference, e.message)

    try:
        result = await paystack_service.initiate_transfer(
            amount=row.amount, recipient=recipient, reference=reference, reason=row.title
        )
    except PaystackError as e:
        if e.outcome_unknown:
            return _fail(db, kind, row_id, reference, UNKNOWN_MESSAGE, outcome_unknown=True)
        return _fail(db, kind, row_id, reference, e.message)
    return _settle(db, kind, actor_user_id, row_id, reference, result)


async def retry(db: Session, kind: PayoutKind, actor_user_id: int, row_id: int):
    """Try a stuck payout again: find out what became of the last transfer,
    and only send a new one if that one is dead."""
    row = lock(db, kind, row_id)
    previous_status = row.status
    if previous_status not in (ExpenseStatus.FAILED, ExpenseStatus.AWAITING_OTP):
        raise ConflictError("Only a failed or unapproved payout can be retried")
    kind.check_retry(db, row)
    # Claim it, so a double click can't start two transfers.
    row.status = ExpenseStatus.PENDING
    db.commit()

    last_reference = row.payout_reference or ""
    # Anything without our prefix was never sent to Paystack.
    if not last_reference.startswith(kind.prefix):
        return await send(db, kind, actor_user_id, row)

    try:
        last = await paystack_service.verify_transfer(last_reference)
    except PaystackError as e:
        row = lock(db, kind, row_id)
        if row.status == ExpenseStatus.PENDING:
            row.status = previous_status
        db.commit()
        raise GatewayError(f"Could not check the last transfer with Paystack: {e.message}")

    if last is None:
        # Reusing the reference means that if the first request does turn up
        # late, Paystack rejects it as a duplicate.
        return await send(db, kind, actor_user_id, row, last_reference)
    if str(last.get("status") or "").lower() in DEAD_STATUSES:
        return await send(db, kind, actor_user_id, row)
    return _settle(db, kind, actor_user_id, row_id, last_reference, last)


def process_webhook(
    db: Session, kinds: list[PayoutKind], event_type: str, data: dict
) -> str:
    """Handle transfer.success / transfer.failed / transfer.reversed. Stages
    changes only; the caller commits."""
    reference = str(data.get("reference") or "")
    kind = next((k for k in kinds if reference.startswith(k.prefix)), None)
    if kind is None:
        return "ignored"
    match = db.query(kind.model.id).filter(kind.model.payout_reference == reference).first()
    if match is None:
        return "ignored"
    row = lock(db, kind, match.id)

    if row.status == ExpenseStatus.PAID_OUT:
        if event_type != "transfer.reversed":
            return "already_paid"
        row.status = ExpenseStatus.FAILED
        row.raw_payout_payload = {**data, "status": "reversed"}
        row.paid_out_at = None
        row.paid_out_by = None
        kind.on_reversed(db, row)
        return "reversed"

    # Webhooks can arrive out of order. Nothing follows a reversal.
    if (row.raw_payout_payload or {}).get("status") == "reversed":
        return "already_reversed"

    status = event_type.removeprefix("transfer.")
    _apply(db, kind, row.requested_by, row, {**data, "status": status})
    return "ok"
