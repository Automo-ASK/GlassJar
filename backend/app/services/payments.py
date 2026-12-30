from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Optional
from uuid import uuid4

from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.errors import (
    ConflictError,
    ForbiddenError,
    GatewayError,
    InvalidInputError,
    NotFoundError,
)
from app.core.money import to_money
from app.models import (
    Collection,
    CollectionEntry,
    CollectionStatus,
    EntryStatus,
    Event,
    Member,
    Payment,
    PaymentChannel,
    PaymentStatus,
    TicketOrder,
    User,
    WebhookEvent,
)
from app.schemas.payments import ManualMarkIn
from app.services import (
    audit,
    event_payouts,
    events as events_service,
    expenses as expenses_service,
    ledger,
    payouts,
)
from app.services.paystack import (
    ACCOUNT_LIFETIME,
    PaystackError,
    amount_with_fee,
    from_kobo,
    paystack_service,
)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def get_payment_by_reference(db: Session, payment_reference: str) -> Payment:
    payment = (
        db.query(Payment)
        .filter(Payment.payment_reference == payment_reference)
        .first()
    )
    if payment is None:
        raise NotFoundError("Payment not found")
    return payment


def submit_payment_form(
    db: Session, payment: Payment, collection: Collection, values: dict
) -> Payment:
    """Validate and store a guest's answers to the collection's custom form,
    submitted after checkout and before the confirmation screen."""
    field_defs = collection.custom_fields or []
    for field in field_defs:
        key = field["key"]
        value = values.get(key)
        if field.get("required") and (value is None or value == ""):
            raise InvalidInputError(f"'{field['label']}' is required")
        if value is None or value == "":
            continue
        if field["type"] == "select" and value not in (field.get("options") or []):
            raise InvalidInputError(f"'{field['label']}' has an invalid selection")
        if field["type"] == "checkbox" and not isinstance(value, bool):
            raise InvalidInputError(f"'{field['label']}' must be true or false")
        if field["type"] == "number":
            try:
                float(value)
            except (TypeError, ValueError):
                raise InvalidInputError(f"'{field['label']}' must be a number")

    payment.form_responses = values
    payment.form_submitted_at = _now()
    db.commit()
    db.refresh(payment)
    return payment


# ── Checkout initiation ───────────────────────────────────────────────────────
#
# Paystack opens a one-time bank account for each payment and the payer
# transfers to it directly, so there is no hosted checkout page and we never
# see card details. The `charge.success` webhook confirms it, keyed by our
# payment_reference; `sync_payment` can ask Paystack directly if that's late.

async def _create_virtual_account_payment(
    db: Session,
    *,
    title: str,
    amount: Decimal,
    reference: str,
    customer_email: str,
    customer_name: str,
    payer_email: Optional[str],
    collection: Optional[Collection] = None,
    entry: Optional[CollectionEntry] = None,
    ticket_order: Optional[TicketOrder] = None,
    charge_amount: Optional[Decimal] = None,
) -> Payment:
    """`amount` is what the organiser keeps. `charge_amount` is what the
    payer sends, when that also covers the gateway's fee."""
    charge_amount = charge_amount or amount
    payment = Payment(
        collection_id=collection.id if collection else None,
        ticket_order_id=ticket_order.id if ticket_order else None,
        entry_id=entry.id if entry else None,
        member_id=entry.member_id if entry else None,
        amount=amount,
        channel=PaymentChannel.CHECKOUT,
        payment_reference=reference,
        status=PaymentStatus.PENDING,
        payer_email=payer_email,
    )
    db.add(payment)
    db.flush()

    try:
        account = await paystack_service.create_transfer_charge(
            reference=reference,
            amount=charge_amount,
            email=customer_email,
            metadata={"paid_for": title, "payer_name": customer_name},
        )
    except PaystackError as e:
        db.rollback()
        raise GatewayError(f"Payment gateway error: {e.message}")

    payment.va_account_number = account["account_number"]
    payment.va_bank_name = (account.get("bank") or {}).get("name")
    payment.va_amount = charge_amount
    payment.va_expires_at = _parse_time(account.get("account_expires_at")) or (
        _now() + ACCOUNT_LIFETIME
    )
    db.commit()
    db.refresh(payment)
    return payment


def _parse_time(value: Optional[str]) -> Optional[datetime]:
    try:
        parsed = datetime.fromisoformat((value or "").replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _still_payable(payment: Payment) -> bool:
    """Whether the payer can still transfer to this payment's account. A dead
    account must not be handed out again."""
    if not payment.va_account_number or payment.va_expires_at is None:
        return False
    expires_at = payment.va_expires_at
    if expires_at.tzinfo is None:  # SQLite drops the timezone
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    return expires_at > _now() + timedelta(minutes=2)


async def member_pay(
    db: Session, user: User, collection: Collection, redirect_url: str
) -> Payment:
    member = (
        db.query(Member)
        .filter(
            Member.community_id == collection.community_id,
            Member.user_id == user.id,
        )
        .first()
    )
    if member is None:
        raise ForbiddenError("Not a community member")
    entry = (
        db.query(CollectionEntry)
        .filter(
            CollectionEntry.collection_id == collection.id,
            CollectionEntry.member_id == member.id,
        )
        .first()
    )
    if entry is None:
        raise ForbiddenError("Not enrolled in this collection")
    if collection.status != CollectionStatus.ACTIVE:
        raise InvalidInputError("Collection is not active")
    if entry.status != EntryStatus.PENDING:
        raise InvalidInputError("No pending amount due")

    existing = (
        db.query(Payment)
        .filter(
            Payment.entry_id == entry.id,
            Payment.status == PaymentStatus.PENDING,
            Payment.channel == PaymentChannel.CHECKOUT,
        )
        .order_by(Payment.id.desc())
        .first()
    )
    if existing and _still_payable(existing):
        return existing

    return await _create_virtual_account_payment(
        db,
        title=collection.title,
        collection=collection,
        amount=entry.amount_due,
        reference=f"GlassJar-{collection.id}-{entry.id}-{uuid4().hex[:8]}",
        customer_email=user.email,
        customer_name=user.full_name,
        payer_email=user.email,
        entry=entry,
    )


async def public_pay(
    db: Session,
    collection: Collection,
    redirect_url: str,
    payer_email: Optional[str],
) -> Payment:
    """Anyone-with-the-link checkout: no roster match, no CollectionEntry.
    Amount is fixed at the collection's per-payer amount."""
    if collection.status != CollectionStatus.ACTIVE:
        raise InvalidInputError("Collection is not active")

    email = payer_email or f"guest-{uuid4().hex[:8]}@GlassJar.app"
    return await _create_virtual_account_payment(
        db,
        title=collection.title,
        collection=collection,
        amount=collection.amount_per_member,
        reference=f"GlassJar-{collection.id}-guest-{uuid4().hex[:8]}",
        customer_email=email,
        customer_name="Guest",
        payer_email=payer_email,
    )


async def start_ticket_payment(db: Session, order: TicketOrder) -> Payment:
    """Open a virtual account for a reserved ticket order. If the gateway
    fails for any reason the seats are released straight away."""
    order_id = order.id
    event = db.get(Event, order.event_id)
    try:
        return await _create_virtual_account_payment(
            db,
            title=event.title,
            ticket_order=order,
            amount=order.amount,
            charge_amount=amount_with_fee(order.amount),
            reference=f"GlassJar-ticket-{order_id}-{uuid4().hex[:8]}",
            customer_email=order.buyer_email,
            customer_name=order.buyer_name,
            payer_email=order.buyer_email,
        )
    except Exception:
        db.rollback()
        events_service.release_order(db, order_id)
        raise


def total_collected(db: Session, collection_id: int) -> Decimal:
    total = (
        db.query(func.coalesce(func.sum(Payment.amount), 0))
        .filter(Payment.collection_id == collection_id, Payment.status == PaymentStatus.PAID)
        .scalar()
    )
    return to_money(total)


# ── Reconciliation ────────────────────────────────────────────────────────────

def _apply_paid(db: Session, payment_id: int, verification: dict) -> bool:
    """Transition a payment to PAID under a row lock. Returns False when it was
    already reconciled. Stages changes only — the caller commits."""
    locked = (
        db.query(Payment)
        .filter(Payment.id == payment_id)
        .populate_existing()
        .with_for_update()
        .one()
    )
    if locked.status in (PaymentStatus.PAID, PaymentStatus.REVERSED):
        return False

    locked.status = PaymentStatus.PAID
    locked.raw_verification_payload = verification
    locked.paid_at = _now()

    if locked.entry_id is not None:
        entry = db.get(CollectionEntry, locked.entry_id)
        entry.status = EntryStatus.PAID
        entry.paid_at = _now()

    if locked.ticket_order_id is not None:
        # Ticket money counts towards the event's own balance. It never goes
        # near a community ledger.
        events_service.fulfil_paid_order(db, locked.ticket_order_id)
        return True

    ledger.record_credit(
        db,
        community_id=db.get(Collection, locked.collection_id).community_id,
        amount=locked.amount,
        reference_type="payment",
        reference_id=locked.id,
        description=f"Payment {locked.payment_reference}",
    )
    return True


async def sync_payment(db: Session, payment: Payment) -> str:
    """Ask Paystack directly whether a payment landed, for when the webhook
    is late or never came."""
    if payment.status == PaymentStatus.PAID:
        return "already_paid"
    if payment.status != PaymentStatus.PENDING or payment.channel != PaymentChannel.CHECKOUT:
        return "not_paid"
    try:
        data = await paystack_service.verify_transaction(payment.payment_reference)
    except PaystackError as e:
        # A 4xx means Paystack has no such payment; anything else is no answer.
        return "check_failed" if e.outcome_unknown else "not_paid"

    outcome = _process_charge(db, {**data, "reference": payment.payment_reference})
    db.commit()
    return "reconciled" if outcome == "ok" else outcome


def handle_webhook(db: Session, payload: dict) -> str:
    """Process one Paystack webhook delivery exactly once.

    The WebhookEvent row and whatever state change it causes land in a
    single transaction; a concurrent duplicate delivery loses on the unique
    event key and rolls back cleanly.
    """
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), dict):
        return "ignored"
    event_type = str(payload.get("event") or "")
    data = payload["data"]
    # `data.id` belongs to the charge or transfer, not the delivery: one
    # transfer sends both transfer.success and transfer.reversed under it.
    event_key = (
        f"paystack:{event_type}:{data['id']}" if data.get("id") else f"unkeyed-{uuid4().hex}"
    )[:128]

    if db.query(WebhookEvent).filter(WebhookEvent.event_key == event_key).first():
        return "duplicate"

    event = WebhookEvent(provider="paystack", event_key=event_key, payload=payload)
    db.add(event)

    if event_type == "charge.success":
        outcome = _process_charge(db, data)
    elif event_type in ("transfer.success", "transfer.failed", "transfer.reversed"):
        outcome = payouts.process_webhook(
            db, [expenses_service.PAYOUT, event_payouts.PAYOUT], event_type, data
        )
    else:
        outcome = "ignored"

    event.outcome = outcome
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        return "duplicate"
    return outcome


def _process_charge(db: Session, data: dict) -> str:
    """Apply a Paystack transaction (from a webhook or a verify call) to our
    payment. Stages changes only; the caller commits."""
    reference = data.get("reference")
    if not reference:
        return "ignored"
    payment = (
        db.query(Payment).filter(Payment.payment_reference == reference).first()
    )
    if payment is None:
        return "ignored"
    if payment.status in (PaymentStatus.PAID, PaymentStatus.REVERSED):
        return "already_paid"

    if str(data.get("status", "")).lower() != "success":
        return "not_paid"
    expected = payment.va_amount or payment.amount
    if data.get("currency", "NGN") != "NGN" or from_kobo(data.get("amount")) < expected:
        return "underpaid"

    return "ok" if _apply_paid(db, payment.id, data) else "already_paid"


# ── Manual actions ────────────────────────────────────────────────────────────

def mark_paid_manual(
    db: Session,
    actor: Member,
    collection: Collection,
    entry: CollectionEntry,
    data: ManualMarkIn,
) -> Payment:
    if entry.status != EntryStatus.PENDING:
        raise ConflictError("Entry is not pending")

    payment = Payment(
        collection_id=collection.id,
        entry_id=entry.id,
        member_id=entry.member_id,
        amount=entry.amount_due,
        channel=data.channel,
        payment_reference=f"manual-{uuid4().hex[:12]}",
        status=PaymentStatus.PAID,
        recorded_by=actor.user_id,
        paid_at=_now(),
    )
    db.add(payment)
    db.flush()

    entry.status = EntryStatus.PAID
    entry.paid_at = payment.paid_at
    entry.note = data.note
    entry.marked_by = actor.user_id

    ledger.record_credit(
        db,
        community_id=collection.community_id,
        amount=payment.amount,
        reference_type="payment",
        reference_id=payment.id,
        description=f"Manual {data.channel.value} payment {payment.payment_reference}",
    )
    audit.log(
        db,
        community_id=collection.community_id,
        actor_user_id=actor.user_id,
        action="entry_marked_paid",
        entity_type="collection_entry",
        entity_id=entry.id,
        data={"channel": data.channel.value, "note": data.note},
    )
    db.commit()
    db.refresh(payment)
    return payment


def waive_entry(
    db: Session,
    actor: Member,
    collection: Collection,
    entry: CollectionEntry,
    note: Optional[str],
) -> CollectionEntry:
    if entry.status != EntryStatus.PENDING:
        raise ConflictError("Only pending entries can be waived")
    entry.status = EntryStatus.WAIVED
    entry.note = note
    entry.marked_by = actor.user_id
    audit.log(
        db,
        community_id=collection.community_id,
        actor_user_id=actor.user_id,
        action="entry_waived",
        entity_type="collection_entry",
        entity_id=entry.id,
        data={"note": note},
    )
    db.commit()
    db.refresh(entry)
    return entry


def revert_entry(
    db: Session,
    actor: Member,
    collection: Collection,
    entry: CollectionEntry,
    note: Optional[str],
) -> CollectionEntry:
    """Undo a manual mark or a waive. Manual payments are reversed with a
    balancing debit — ledger history is append-only, never rewritten."""
    if entry.status == EntryStatus.WAIVED:
        entry.status = EntryStatus.PENDING
        entry.note = note
        entry.marked_by = actor.user_id
        action = "waive_reverted"
    elif entry.status == EntryStatus.PAID:
        payment = (
            db.query(Payment)
            .filter(
                Payment.entry_id == entry.id, Payment.status == PaymentStatus.PAID
            )
            .order_by(Payment.id.desc())
            .first()
        )
        if payment is None or payment.channel == PaymentChannel.CHECKOUT:
            raise ConflictError("Verified gateway payments cannot be reverted")
        payment.status = PaymentStatus.REVERSED
        ledger.record_debit(
            db,
            community_id=collection.community_id,
            amount=payment.amount,
            reference_type="manual_reversal",
            reference_id=payment.id,
            description=f"Reversal of manual payment {payment.payment_reference}",
        )
        entry.status = EntryStatus.PENDING
        entry.paid_at = None
        entry.note = note
        entry.marked_by = actor.user_id
        action = "manual_payment_reverted"
    else:
        raise ConflictError("Nothing to revert on this entry")

    audit.log(
        db,
        community_id=collection.community_id,
        actor_user_id=actor.user_id,
        action=action,
        entity_type="collection_entry",
        entity_id=entry.id,
        data={"note": note},
    )
    db.commit()
    db.refresh(entry)
    return entry


# ── Lookups ───────────────────────────────────────────────────────────────────

def get_my_entry(
    db: Session, user: User, collection: Collection
) -> tuple[CollectionEntry, str]:
    member = (
        db.query(Member)
        .filter(
            Member.community_id == collection.community_id,
            Member.user_id == user.id,
        )
        .first()
    )
    if member is None:
        raise ForbiddenError("Not a community member")
    entry = (
        db.query(CollectionEntry)
        .filter(
            CollectionEntry.collection_id == collection.id,
            CollectionEntry.member_id == member.id,
        )
        .first()
    )
    if entry is None:
        raise NotFoundError("Not enrolled in this collection")
    return entry, member.display_name
