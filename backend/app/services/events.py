"""Events and ticket inventory.

Every operation that changes how many seats are taken goes through
`_lock_event` first. That one row lock serialises buyers, webhook
confirmations and organiser actions, which is what prevents overselling.
"""

import secrets
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Optional

from sqlalchemy import and_, case, func, or_
from sqlalchemy.orm import Session, joinedload, selectinload

from app.core.errors import ConflictError, InvalidInputError, NotFoundError
from app.core.money import to_money
from app.models import (
    Event,
    EventPayout,
    EventStatus,
    ExpenseStatus,
    Payment,
    PaymentStatus,
    Ticket,
    TicketOrder,
    TicketOrderStatus,
    TicketStatus,
    TicketType,
    User,
)
from app.schemas.events import (
    MAX_TICKETS_PER_ORDER,
    CheckInOut,
    EventCreateIn,
    EventOut,
    EventUpdateIn,
    OrderCreateIn,
    OrderOut,
    PublicEventOut,
    PublicOrderOut,
    PublicTicketTypeOut,
    TicketOut,
    TicketTypeOut,
)
from app.services import audit
from app.services.paystack import ACCOUNT_LIFETIME, amount_with_fee

# The extra 10 minutes covers a transfer sent just before the bank account
# closes whose webhook is still in flight.
HOLD_LIFETIME = ACCOUNT_LIFETIME + timedelta(minutes=10)

# No 0/O, 1/I/L: codes get read aloud and typed at the door.
CODE_ALPHABET = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"
CODE_LENGTH = 10


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value: Optional[datetime]) -> Optional[datetime]:
    """SQLite hands back naive UTC datetimes; Postgres returns aware ones."""
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


# ── Lookups ───────────────────────────────────────────────────────────────────

def get_event_by_share_token(db: Session, share_token: str) -> Event:
    event = db.query(Event).filter(Event.share_token == share_token).first()
    if event is None:
        raise NotFoundError("Event not found")
    return event


def get_order_by_token(db: Session, order_token: str) -> TicketOrder:
    order = (
        db.query(TicketOrder).filter(TicketOrder.order_token == order_token).first()
    )
    if order is None:
        raise NotFoundError("Ticket order not found")
    return order


def lock_event(db: Session, event_id: int) -> Event:
    # populate_existing: without it the session would keep serving whatever
    # status it read before the lock was granted.
    return (
        db.query(Event)
        .filter(Event.id == event_id)
        .populate_existing()
        .with_for_update()
        .one()
    )


def _fresh_order(db: Session, order_id: int, event_id: int) -> TicketOrder:
    """Re-read an order after taking the event lock."""
    order = (
        db.query(TicketOrder)
        .filter(TicketOrder.id == order_id, TicketOrder.event_id == event_id)
        .populate_existing()
        .first()
    )
    if order is None:
        raise NotFoundError("Ticket order not found")
    return order


# ── Inventory ─────────────────────────────────────────────────────────────────

def _seat_counts(db: Session, event_ids: list[int]) -> dict[int, tuple[int, int]]:
    """{ticket_type_id: (sold, held)} for the given events, in one query."""
    sold = func.sum(
        case(
            (TicketOrder.status == TicketOrderStatus.CONFIRMED, TicketOrder.quantity),
            else_=0,
        )
    )
    held = func.sum(
        case(
            (TicketOrder.status == TicketOrderStatus.PENDING, TicketOrder.quantity),
            else_=0,
        )
    )
    rows = (
        db.query(TicketOrder.ticket_type_id, sold, held)
        .filter(
            TicketOrder.event_id.in_(event_ids),
            or_(
                TicketOrder.status == TicketOrderStatus.CONFIRMED,
                and_(
                    TicketOrder.status == TicketOrderStatus.PENDING,
                    TicketOrder.hold_expires_at > _now(),
                ),
            ),
        )
        .group_by(TicketOrder.ticket_type_id)
        .all()
    )
    return {type_id: (int(s), int(h)) for type_id, s, h in rows}


def _remaining(event: Event, counts: dict[int, tuple[int, int]]) -> dict[int, int]:
    """Seats still sellable per type, after both the type's own quantity and
    the event-wide capacity."""
    taken = {t.id: sum(counts.get(t.id, (0, 0))) for t in event.ticket_types}
    overall = (
        event.capacity - sum(taken.values()) if event.capacity is not None else None
    )
    result = {}
    for t in event.ticket_types:
        left = t.quantity - taken[t.id]
        if overall is not None:
            left = min(left, overall)
        result[t.id] = max(left, 0)
    return result


def _sales_open(event: Event) -> bool:
    return event.status == EventStatus.ACTIVE and _now() < _aware(
        event.ends_at or event.starts_at
    )


# ── Organiser: events ─────────────────────────────────────────────────────────

def create_event(db: Session, actor: User, data: EventCreateIn) -> Event:
    event = Event(
        title=data.title,
        organiser_name=(data.organiser_name or "").strip() or actor.full_name,
        description=data.description,
        venue=data.venue,
        starts_at=data.starts_at.astimezone(timezone.utc),
        ends_at=data.ends_at.astimezone(timezone.utc) if data.ends_at else None,
        capacity=data.capacity,
        status=EventStatus.ACTIVE,
        share_token=secrets.token_urlsafe(12),
        created_by=actor.id,
        ticket_types=[
            TicketType(name=t.name, price=to_money(t.price), quantity=t.quantity)
            for t in data.ticket_types
        ],
    )
    db.add(event)
    db.commit()
    db.refresh(event)
    return event


def update_event(
    db: Session, actor: User, event: Event, data: EventUpdateIn
) -> Event:
    """Edit details and ticket types. Runs under the event lock so limits are
    checked against seats that can't be sold in the meantime. Existing orders
    keep the price they were placed at."""
    event = lock_event(db, event.id)
    if event.status == EventStatus.CANCELLED:
        raise ConflictError("A cancelled event cannot be edited")

    counts = _seat_counts(db, [event.id])
    taken = {t.id: sum(counts.get(t.id, (0, 0))) for t in event.ticket_types}
    total_taken = sum(taken.values())
    if data.capacity is not None and data.capacity < total_taken:
        raise ConflictError(
            f"{total_taken} tickets are already sold or reserved, "
            "so capacity can't go below that"
        )

    existing = {t.id: t for t in event.ticket_types}
    kept = [t.id for t in data.ticket_types if t.id is not None]
    if len(kept) != len(set(kept)) or not set(kept) <= set(existing):
        raise InvalidInputError("That ticket type is not part of this event")

    for type_id, ticket_type in existing.items():
        if type_id in kept:
            continue
        # Any order at all, even a lapsed one: its money may still arrive.
        if (
            db.query(TicketOrder.id)
            .filter(TicketOrder.ticket_type_id == type_id)
            .first()
        ):
            raise ConflictError(
                f"{ticket_type.name} already has orders, so it can't be removed"
            )
        event.ticket_types.remove(ticket_type)

    for t in data.ticket_types:
        if t.id is None:
            event.ticket_types.append(
                TicketType(name=t.name, price=to_money(t.price), quantity=t.quantity)
            )
            continue
        if t.quantity < taken[t.id]:
            raise ConflictError(
                f"{taken[t.id]} {t.name} tickets are already sold or reserved"
            )
        current = existing[t.id]
        current.name = t.name
        current.price = to_money(t.price)
        current.quantity = t.quantity

    event.title = data.title
    event.organiser_name = (
        (data.organiser_name or "").strip() or event.organiser_name
    )
    event.description = data.description
    event.venue = data.venue
    event.starts_at = data.starts_at.astimezone(timezone.utc)
    event.ends_at = data.ends_at.astimezone(timezone.utc) if data.ends_at else None
    event.capacity = data.capacity
    audit.log(
        db,
        actor_user_id=actor.id,
        action="event_updated",
        entity_type="event",
        entity_id=event.id,
        data=data.model_dump(mode="json"),
    )
    db.commit()
    db.refresh(event)
    return event


def money(
    db: Session, event_ids: list[int]
) -> tuple[dict[int, Decimal], dict[int, Decimal]]:
    """({event_id: ticket money taken}, {event_id: money withdrawn}). Payouts
    count from the moment they are requested, and one that may or may not have
    gone through still counts."""
    revenue = (
        db.query(TicketOrder.event_id, func.sum(Payment.amount))
        .join(Payment, Payment.ticket_order_id == TicketOrder.id)
        .filter(
            TicketOrder.event_id.in_(event_ids), Payment.status == PaymentStatus.PAID
        )
        .group_by(TicketOrder.event_id)
        .all()
    )
    withdrawn = (
        db.query(EventPayout.event_id, func.sum(EventPayout.amount))
        .filter(
            EventPayout.event_id.in_(event_ids),
            or_(
                EventPayout.status != ExpenseStatus.FAILED,
                EventPayout.outcome_unknown.is_(True),
            ),
        )
        .group_by(EventPayout.event_id)
        .all()
    )
    return (
        {event_id: to_money(total) for event_id, total in revenue},
        {event_id: to_money(total) for event_id, total in withdrawn},
    )


def balance_of(event_id: int, revenue: dict, withdrawn: dict) -> Decimal:
    return to_money(revenue.get(event_id, 0)) - to_money(withdrawn.get(event_id, 0))


def events_out(db: Session, events: list[Event]) -> list[EventOut]:
    """Sales figures for any number of events in a fixed number of queries."""
    if not events:
        return []
    ids = [e.id for e in events]
    counts = _seat_counts(db, ids)

    revenue, withdrawn = money(db, ids)
    checked_in = dict(
        db.query(Ticket.event_id, func.count(Ticket.id))
        .filter(Ticket.event_id.in_(ids), Ticket.checked_in_at.isnot(None))
        .group_by(Ticket.event_id)
        .all()
    )
    needs_review = dict(
        db.query(TicketOrder.event_id, func.count(TicketOrder.id))
        .filter(
            TicketOrder.event_id.in_(ids),
            TicketOrder.status == TicketOrderStatus.NEEDS_REVIEW,
        )
        .group_by(TicketOrder.event_id)
        .all()
    )

    result = []
    for event in events:
        remaining = _remaining(event, counts)
        types = [
            TicketTypeOut(
                id=t.id,
                name=t.name,
                price=t.price,
                quantity=t.quantity,
                sold=counts.get(t.id, (0, 0))[0],
                held=counts.get(t.id, (0, 0))[1],
                remaining=remaining[t.id],
            )
            for t in event.ticket_types
        ]
        result.append(
            EventOut(
                id=event.id,
                title=event.title,
                organiser_name=event.organiser_name,
                description=event.description,
                venue=event.venue,
                starts_at=_aware(event.starts_at),
                ends_at=_aware(event.ends_at),
                capacity=event.capacity,
                status=event.status,
                sales_open=_sales_open(event),
                share_token=event.share_token,
                created_at=_aware(event.created_at),
                ticket_types=types,
                tickets_sold=sum(t.sold for t in types),
                checked_in=checked_in.get(event.id, 0),
                revenue=revenue.get(event.id, to_money(0)),
                balance=balance_of(event.id, revenue, withdrawn),
                needs_review=needs_review.get(event.id, 0),
            )
        )
    return result


def event_out(db: Session, event: Event) -> EventOut:
    return events_out(db, [event])[0]


def list_events(db: Session, user: User) -> list[EventOut]:
    events = (
        db.query(Event)
        .options(selectinload(Event.ticket_types))
        .filter(Event.created_by == user.id)
        .order_by(Event.starts_at.desc())
        .all()
    )
    return events_out(db, events)


def set_status(db: Session, actor: User, event: Event, status: EventStatus) -> Event:
    event = lock_event(db, event.id)
    if event.status == status:
        return event
    if event.status == EventStatus.CANCELLED:
        raise ConflictError("A cancelled event cannot be reopened")
    previous = event.status
    event.status = status
    audit.log(
        db,
        actor_user_id=actor.id,
        action="event_status_changed",
        entity_type="event",
        entity_id=event.id,
        data={"from": previous.value, "to": status.value},
    )
    db.commit()
    db.refresh(event)
    return event


# ── Buying ────────────────────────────────────────────────────────────────────

def reserve_order(db: Session, event: Event, data: OrderCreateIn) -> TicketOrder:
    """Claim seats. Free orders are confirmed on the spot; paid ones stay
    pending until the hold lapses or the payment webhook lands.

    Commits before returning so the event lock is never held across the
    gateway call that follows.
    """
    event = lock_event(db, event.id)
    if not _sales_open(event):
        raise ConflictError("Ticket sales are closed for this event")

    ticket_type = next(
        (t for t in event.ticket_types if t.id == data.ticket_type_id), None
    )
    if ticket_type is None:
        raise InvalidInputError("That ticket type is not part of this event")

    left = _remaining(event, _seat_counts(db, [event.id]))[ticket_type.id]
    if left < data.quantity:
        raise ConflictError(
            f"Only {left} {ticket_type.name} ticket{'s' if left != 1 else ''} left"
            if left
            else f"{ticket_type.name} tickets are sold out"
        )

    order = TicketOrder(
        event_id=event.id,
        ticket_type_id=ticket_type.id,
        order_token=secrets.token_urlsafe(24),
        buyer_name=data.buyer_name,
        buyer_email=data.buyer_email.lower(),
        buyer_phone=(data.buyer_phone or "").strip() or None,
        quantity=data.quantity,
        amount=to_money(ticket_type.price * data.quantity),
        status=TicketOrderStatus.PENDING,
        hold_expires_at=_now() + HOLD_LIFETIME,
    )
    db.add(order)
    if order.amount == 0:
        _issue_tickets(db, order)
    db.commit()
    db.refresh(order)
    return order


def release_order(db: Session, order_id: int) -> None:
    """Checkout never started — give the seats back immediately."""
    db.query(TicketOrder).filter(
        TicketOrder.id == order_id, TicketOrder.status == TicketOrderStatus.PENDING
    ).update({"status": TicketOrderStatus.FAILED}, synchronize_session=False)
    db.commit()


def _new_code(db: Session) -> str:
    while True:
        code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))
        if not db.query(Ticket.id).filter(Ticket.code == code).first():
            return code


def _issue_tickets(db: Session, order: TicketOrder) -> None:
    order.status = TicketOrderStatus.CONFIRMED
    order.confirmed_at = _now()
    # event_id is read from the order, which may not be flushed yet.
    order.tickets.extend(
        Ticket(event_id=order.event_id, code=_new_code(db), status=TicketStatus.VALID)
        for _ in range(order.quantity)
    )


def fulfil_paid_order(db: Session, order_id: int) -> Event:
    """Money has arrived for an order. Stages changes only — the webhook
    handler commits them together with the payment and ledger rows.

    A transfer can land after the hold lapsed and the seats went to someone
    else, so availability is checked again. If there is no seat the order is
    flagged for the organiser: the money is real and must not be dropped.
    """
    event_id = (
        db.query(TicketOrder.event_id).filter(TicketOrder.id == order_id).scalar()
    )
    event = lock_event(db, event_id)
    order = _fresh_order(db, order_id, event_id)
    if order.status not in (TicketOrderStatus.PENDING, TicketOrderStatus.FAILED):
        return event

    if event.status == EventStatus.CANCELLED:
        order.status = TicketOrderStatus.NEEDS_REVIEW
        order.note = "Payment arrived after the event was cancelled"
        return event

    hold_is_live = (
        order.status == TicketOrderStatus.PENDING
        and _aware(order.hold_expires_at) > _now()
    )
    if not hold_is_live:
        left = _remaining(event, _seat_counts(db, [event.id]))[order.ticket_type_id]
        if left < order.quantity:
            order.status = TicketOrderStatus.NEEDS_REVIEW
            order.note = "Payment arrived after the hold expired and the seats were sold"
            return event

    _issue_tickets(db, order)
    return event


# ── Organiser: orders ─────────────────────────────────────────────────────────

def list_orders(db: Session, event: Event) -> list[OrderOut]:
    """Orders that hold money, seats, or a live reservation. Abandoned
    checkouts are left out."""
    checked_in = dict(
        db.query(Ticket.order_id, func.count(Ticket.id))
        .filter(Ticket.event_id == event.id, Ticket.checked_in_at.isnot(None))
        .group_by(Ticket.order_id)
        .all()
    )
    orders = (
        db.query(TicketOrder)
        .options(joinedload(TicketOrder.ticket_type))
        .filter(
            TicketOrder.event_id == event.id,
            TicketOrder.status != TicketOrderStatus.FAILED,
            or_(
                TicketOrder.status != TicketOrderStatus.PENDING,
                TicketOrder.hold_expires_at > _now(),
            ),
        )
        .order_by(TicketOrder.id.desc())
        .all()
    )
    return [_order_out(o, checked_in.get(o.id, 0)) for o in orders]


def _order_out(order: TicketOrder, checked_in: int) -> OrderOut:
    return OrderOut(
        id=order.id,
        order_token=order.order_token,
        status=order.status,
        buyer_name=order.buyer_name,
        buyer_email=order.buyer_email,
        buyer_phone=order.buyer_phone,
        ticket_type_name=order.ticket_type.name,
        quantity=order.quantity,
        amount=order.amount,
        checked_in=checked_in,
        note=order.note,
        created_at=_aware(order.created_at),
        confirmed_at=_aware(order.confirmed_at),
    )


def issue_flagged_order(
    db: Session, actor: User, event: Event, order_id: int
) -> OrderOut:
    """Organiser's call to honour a flagged payment, even past capacity."""
    event = lock_event(db, event.id)
    order = _fresh_order(db, order_id, event.id)
    if order.status != TicketOrderStatus.NEEDS_REVIEW:
        raise ConflictError("Only orders flagged for review can be issued")
    if event.status == EventStatus.CANCELLED:
        raise ConflictError("This event is cancelled — refund the order instead")
    _issue_tickets(db, order)
    audit.log(
        db,
        actor_user_id=actor.id,
        action="ticket_order_issued",
        entity_type="ticket_order",
        entity_id=order.id,
        data={"quantity": order.quantity},
    )
    db.commit()
    db.refresh(order)
    return _order_out(order, 0)


def record_refund(
    db: Session, actor: User, event: Event, order_id: int, note: Optional[str]
) -> OrderOut:
    """Record a refund the organiser made outside the app: void the tickets,
    free the seats, and take the sale off the event's balance. No money moves
    here."""
    event = lock_event(db, event.id)
    order = _fresh_order(db, order_id, event.id)
    if order.status not in (TicketOrderStatus.CONFIRMED, TicketOrderStatus.NEEDS_REVIEW):
        raise ConflictError("This order has nothing to refund")

    # The status flip has to exclude a check-in racing us at the door, so it
    # is a conditional UPDATE rather than a read followed by a write.
    voided = (
        db.query(Ticket)
        .filter(
            Ticket.order_id == order.id,
            Ticket.status == TicketStatus.VALID,
            Ticket.checked_in_at.is_(None),
        )
        .update({"status": TicketStatus.VOID}, synchronize_session=False)
    )
    if order.status == TicketOrderStatus.CONFIRMED and voided != order.quantity:
        db.rollback()
        raise ConflictError("A ticket on this order has already been used")

    payment = (
        db.query(Payment)
        .filter(
            Payment.ticket_order_id == order.id, Payment.status == PaymentStatus.PAID
        )
        .first()
    )
    if payment is not None:
        payment.status = PaymentStatus.REVERSED

    order.status = TicketOrderStatus.REFUNDED
    order.note = note
    audit.log(
        db,
        actor_user_id=actor.id,
        action="ticket_order_refunded",
        entity_type="ticket_order",
        entity_id=order.id,
        data={"amount": str(order.amount), "note": note},
    )
    db.commit()
    db.refresh(order)
    return _order_out(order, 0)


# ── Door ──────────────────────────────────────────────────────────────────────

def normalise_code(raw: str) -> str:
    return "".join(c for c in raw.upper() if c.isalnum())


def check_in(db: Session, actor: User, event: Event, raw_code: str) -> CheckInOut:
    if event.status == EventStatus.CANCELLED:
        raise ConflictError("This event is cancelled")

    code = normalise_code(raw_code)
    # Conditional UPDATE: of two scanners reading the same QR at once, exactly
    # one matches a row with checked_in_at still null.
    admitted = (
        db.query(Ticket)
        .filter(
            Ticket.event_id == event.id,
            Ticket.code == code,
            Ticket.status == TicketStatus.VALID,
            Ticket.checked_in_at.is_(None),
        )
        .update(
            {"checked_in_at": _now(), "checked_in_by": actor.id},
            synchronize_session=False,
        )
    )
    db.commit()

    ticket = (
        db.query(Ticket)
        .options(joinedload(Ticket.order).joinedload(TicketOrder.ticket_type))
        .filter(Ticket.event_id == event.id, Ticket.code == code)
        .first()
    )
    if ticket is None:
        return CheckInOut(result="not_found", code=code)
    if admitted:
        result = "admitted"
    elif ticket.status == TicketStatus.VOID:
        result = "void"
    else:
        result = "already_used"
    return CheckInOut(
        result=result,
        code=code,
        buyer_name=ticket.order.buyer_name,
        ticket_type_name=ticket.order.ticket_type.name,
        checked_in_at=_aware(ticket.checked_in_at),
    )


# ── Public views ──────────────────────────────────────────────────────────────

def public_event_out(db: Session, event: Event) -> PublicEventOut:
    remaining = _remaining(event, _seat_counts(db, [event.id]))
    return PublicEventOut(
        title=event.title,
        description=event.description,
        organiser_name=event.organiser_name,
        venue=event.venue,
        starts_at=_aware(event.starts_at),
        ends_at=_aware(event.ends_at),
        status=event.status,
        sales_open=_sales_open(event),
        ticket_types=[
            PublicTicketTypeOut(
                id=t.id,
                name=t.name,
                price=t.price,
                remaining=remaining[t.id],
                totals=[
                    amount_with_fee(t.price * n)
                    for n in range(1, MAX_TICKETS_PER_ORDER + 1)
                ],
            )
            for t in event.ticket_types
        ],
    )


def public_order_out(db: Session, order: TicketOrder) -> PublicOrderOut:
    event = db.get(Event, order.event_id)
    payment = (
        db.query(Payment).filter(Payment.ticket_order_id == order.id).first()
    )
    pending = order.status == TicketOrderStatus.PENDING
    expired = pending and _aware(order.hold_expires_at) <= _now()
    # Only show an account number while it is safe to send money to it.
    pay_to = payment if pending and not expired else None
    return PublicOrderOut(
        order_token=order.order_token,
        status=order.status,
        hold_expired=expired,
        hold_expires_at=_aware(order.hold_expires_at) if pending else None,
        event_title=event.title,
        event_status=event.status,
        event_share_token=event.share_token,
        organiser_name=event.organiser_name,
        venue=event.venue,
        starts_at=_aware(event.starts_at),
        ends_at=_aware(event.ends_at),
        ticket_type_name=order.ticket_type.name,
        quantity=order.quantity,
        amount=order.amount,
        buyer_name=order.buyer_name,
        va_account_number=pay_to.va_account_number if pay_to else None,
        va_bank_name=pay_to.va_bank_name if pay_to else None,
        # If the gateway didn't say when the account closes, quote our own
        # shorter limit rather than letting the buyer cut it too fine.
        va_expires_at=(
            _aware(pay_to.va_expires_at or pay_to.created_at + ACCOUNT_LIFETIME)
            if pay_to
            else None
        ),
        va_amount=pay_to.va_amount if pay_to else None,
        tickets=[
            TicketOut(
                code=t.code, status=t.status, checked_in_at=_aware(t.checked_in_at)
            )
            for t in order.tickets
        ],
    )
