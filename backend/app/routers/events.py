from fastapi import APIRouter, Depends, Request, status
from sqlalchemy.orm import Session

from app.core.deps import get_current_user, get_own_event
from app.core.rate_limit import limiter
from app.database import get_db
from app.models import Event, Payment, User
from app.schemas.events import (
    CheckInIn,
    CheckInOut,
    EventCreateIn,
    EventOut,
    EventPayoutIn,
    EventPayoutOut,
    EventStatusIn,
    EventUpdateIn,
    OrderCreateIn,
    OrderOut,
    PublicEventOut,
    PublicOrderOut,
)
from app.schemas.payments import NoteIn
from app.services import event_payouts
from app.services import events as events_service
from app.services import payments as payments_service

router = APIRouter(tags=["events"])
public_router = APIRouter(prefix="/public", tags=["public"])


@router.post("/events", status_code=status.HTTP_201_CREATED, response_model=EventOut)
def create_event(
    body: EventCreateIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    event = events_service.create_event(db, user, body)
    return events_service.event_out(db, event)


@router.get("/events", response_model=list[EventOut])
def list_events(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return events_service.list_events(db, user)


@router.get("/events/{event_id}", response_model=EventOut)
def get_event(event: Event = Depends(get_own_event), db: Session = Depends(get_db)):
    return events_service.event_out(db, event)


@router.put("/events/{event_id}", response_model=EventOut)
def update_event(
    body: EventUpdateIn,
    event: Event = Depends(get_own_event),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    event = events_service.update_event(db, user, event, body)
    return events_service.event_out(db, event)


@router.patch("/events/{event_id}/status", response_model=EventOut)
def set_event_status(
    body: EventStatusIn,
    event: Event = Depends(get_own_event),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    event = events_service.set_status(db, user, event, body.status)
    return events_service.event_out(db, event)


@router.get("/events/{event_id}/orders", response_model=list[OrderOut])
def list_orders(event: Event = Depends(get_own_event), db: Session = Depends(get_db)):
    return events_service.list_orders(db, event)


@router.post("/events/{event_id}/orders/{order_id}/issue", response_model=OrderOut)
def issue_order(
    order_id: int,
    event: Event = Depends(get_own_event),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return events_service.issue_flagged_order(db, user, event, order_id)


@router.post("/events/{event_id}/orders/{order_id}/refund", response_model=OrderOut)
def refund_order(
    order_id: int,
    body: NoteIn,
    event: Event = Depends(get_own_event),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return events_service.record_refund(db, user, event, order_id, body.note)


@router.post("/events/{event_id}/check-in", response_model=CheckInOut)
def check_in(
    body: CheckInIn,
    event: Event = Depends(get_own_event),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return events_service.check_in(db, user, event, body.code)


@router.get("/events/{event_id}/payouts", response_model=list[EventPayoutOut])
def list_payouts(event: Event = Depends(get_own_event), db: Session = Depends(get_db)):
    return event_payouts.list_payouts(db, event)


@router.post(
    "/events/{event_id}/payouts",
    status_code=status.HTTP_201_CREATED,
    response_model=EventPayoutOut,
)
async def withdraw(
    body: EventPayoutIn,
    event: Event = Depends(get_own_event),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return await event_payouts.withdraw(db, user, event, body)


@router.post("/events/{event_id}/payouts/{payout_id}/retry", response_model=EventPayoutOut)
async def retry_payout(
    payout_id: int,
    event: Event = Depends(get_own_event),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return await event_payouts.retry(db, user, event, payout_id)


# ── Guest (no account) ────────────────────────────────────────────────────────

@public_router.get("/events/{share_token}", response_model=PublicEventOut)
def public_event(share_token: str, db: Session = Depends(get_db)):
    event = events_service.get_event_by_share_token(db, share_token)
    return events_service.public_event_out(db, event)


@public_router.post(
    "/events/{share_token}/orders",
    status_code=status.HTTP_201_CREATED,
    response_model=PublicOrderOut,
)
@limiter.limit("10/minute")
async def create_order(
    request: Request,
    share_token: str,
    body: OrderCreateIn,
    db: Session = Depends(get_db),
):
    event = events_service.get_event_by_share_token(db, share_token)
    order = events_service.reserve_order(db, event, body)
    if order.amount > 0:
        await payments_service.start_ticket_payment(db, order)
    return events_service.public_order_out(db, order)


@public_router.get("/orders/{order_token}", response_model=PublicOrderOut)
def public_order(order_token: str, db: Session = Depends(get_db)):
    order = events_service.get_order_by_token(db, order_token)
    return events_service.public_order_out(db, order)


@public_router.post("/orders/{order_token}/sync", response_model=PublicOrderOut)
@limiter.limit("10/minute")
async def sync_public_order(
    request: Request, order_token: str, db: Session = Depends(get_db)
):
    """The buyer says they've paid: ask Paystack now instead of waiting for
    the webhook."""
    order = events_service.get_order_by_token(db, order_token)
    payment = db.query(Payment).filter(Payment.ticket_order_id == order.id).first()
    if payment is not None:
        await payments_service.sync_payment(db, payment)
        db.expire_all()
    return events_service.public_order_out(db, order)
