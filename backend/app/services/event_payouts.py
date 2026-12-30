"""Withdrawing an event's ticket money to the organiser's bank account."""

from sqlalchemy.orm import Session

from app.core.errors import InvalidInputError, NotFoundError
from app.models import Event, EventPayout, ExpenseStatus, User
from app.schemas.events import EventPayoutIn
from app.services import audit, payouts
from app.services.events import balance_of, lock_event, money
from app.services.payouts import PayoutKind


def _check_balance(db: Session, event_id: int, amount) -> None:
    """Runs under the event lock, so two withdrawals can't both spend the
    same money."""
    lock_event(db, event_id)
    balance = balance_of(event_id, *money(db, [event_id]))
    if amount > balance:
        raise InvalidInputError(f"Only \u20a6{max(balance, 0):,.2f} is available to withdraw")


def _check_retry(db: Session, payout: EventPayout) -> None:
    # An unapproved or unconfirmed payout is already counted as withdrawn.
    if payout.status == ExpenseStatus.FAILED and not payout.outcome_unknown:
        _check_balance(db, payout.event_id, payout.amount)


def _log(db: Session, action: str, actor_user_id: int, payout: EventPayout) -> None:
    audit.log(
        db,
        actor_user_id=actor_user_id,
        action=action,
        entity_type="event_payout",
        entity_id=payout.id,
        data={"event_id": payout.event_id, "payout_reference": payout.payout_reference},
    )


def _on_reversed(db: Session, payout: EventPayout) -> None:
    payout.outcome_unknown = False
    payout.payout_error = "The bank returned this money, so it is back in your balance."
    _log(db, "event_payout_reversed", payout.requested_by, payout)


def _on_failed(payout: EventPayout, outcome_unknown: bool) -> None:
    payout.outcome_unknown = outcome_unknown


PAYOUT = PayoutKind(
    model=EventPayout,
    prefix="glassjar-evt-",
    check_retry=_check_retry,
    on_paid=lambda db, actor_id, payout: _log(db, "event_payout_paid", actor_id, payout),
    on_reversed=_on_reversed,
    on_failed=_on_failed,
)


async def withdraw(db: Session, user: User, event: Event, data: EventPayoutIn) -> EventPayout:
    _check_balance(db, event.id, data.amount)
    payout = EventPayout(
        event_id=event.id,
        title=f"Ticket sales: {event.title}"[:255],
        status=ExpenseStatus.PENDING,
        outcome_unknown=False,
        requested_by=user.id,
        **data.model_dump(),
    )
    db.add(payout)
    db.flush()
    _log(db, "event_payout_requested", user.id, payout)
    db.commit()
    return await payouts.send(db, PAYOUT, user.id, payout)


async def retry(db: Session, user: User, event: Event, payout_id: int) -> EventPayout:
    payout = db.get(EventPayout, payout_id)
    if payout is None or payout.event_id != event.id:
        raise NotFoundError("Withdrawal not found")
    return await payouts.retry(db, PAYOUT, user.id, payout.id)


def list_payouts(db: Session, event: Event) -> list[EventPayout]:
    return (
        db.query(EventPayout)
        .filter(EventPayout.event_id == event.id)
        .order_by(EventPayout.id.desc())
        .all()
    )
