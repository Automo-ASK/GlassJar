from datetime import datetime, timezone
from decimal import Decimal
from typing import Optional

from sqlalchemy import (
    JSON,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Numeric,
    String,
    Text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base
from app.models.enums import (
    EventStatus,
    ExpenseStatus,
    TicketOrderStatus,
    TicketStatus,
    db_enum,
)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Event(Base):
    """A ticketed event, run by the user who created it. Events are their own
    product: they have no community, and ticket money never enters a community
    ledger. An event's balance is its paid orders less its payouts.

    The event row doubles as the inventory lock: anything that sells, issues
    or voids tickets takes `SELECT … FOR UPDATE` on it first, so two buyers
    can never both be sold the last seat.
    """

    __tablename__ = "events"
    __table_args__ = (
        CheckConstraint("capacity IS NULL OR capacity > 0", name="ck_events_capacity_positive"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    # Shown to buyers as "Hosted by".
    organiser_name: Mapped[str] = mapped_column(String(255))
    title: Mapped[str] = mapped_column(String(255))
    description: Mapped[Optional[str]] = mapped_column(Text)
    venue: Mapped[str] = mapped_column(String(255))
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ends_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    # Overall cap across every ticket type; null means the type quantities rule.
    capacity: Mapped[Optional[int]] = mapped_column()
    status: Mapped[EventStatus] = mapped_column(
        db_enum(EventStatus), default=EventStatus.ACTIVE
    )
    share_token: Mapped[str] = mapped_column(String(32), unique=True, index=True)
    created_by: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)

    ticket_types: Mapped[list["TicketType"]] = relationship(
        back_populates="event",
        cascade="all, delete-orphan",
        order_by="TicketType.id",
    )


class TicketType(Base):
    __tablename__ = "ticket_types"
    __table_args__ = (
        CheckConstraint("price >= 0", name="ck_ticket_types_price_positive"),
        CheckConstraint("quantity > 0", name="ck_ticket_types_quantity_positive"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    event_id: Mapped[int] = mapped_column(ForeignKey("events.id"), index=True)
    name: Mapped[str] = mapped_column(String(120))
    price: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    quantity: Mapped[int] = mapped_column()

    event: Mapped[Event] = relationship(back_populates="ticket_types")


class TicketOrder(Base):
    """One guest purchase: N tickets of one type.

    A pending order reserves its seats until `hold_expires_at`. Expiry is
    evaluated when seats are counted — there is no job flipping a status.
    `order_token` is the buyer's only credential, so it must stay secret.
    """

    __tablename__ = "ticket_orders"
    __table_args__ = (
        CheckConstraint("quantity > 0", name="ck_ticket_orders_quantity_positive"),
        CheckConstraint("amount >= 0", name="ck_ticket_orders_amount_positive"),
        Index("ix_ticket_orders_event_status", "event_id", "status"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    event_id: Mapped[int] = mapped_column(ForeignKey("events.id"))
    ticket_type_id: Mapped[int] = mapped_column(ForeignKey("ticket_types.id"), index=True)
    order_token: Mapped[str] = mapped_column(String(48), unique=True, index=True)
    buyer_name: Mapped[str] = mapped_column(String(255))
    buyer_email: Mapped[str] = mapped_column(String(255))
    buyer_phone: Mapped[Optional[str]] = mapped_column(String(32))
    quantity: Mapped[int] = mapped_column()
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    status: Mapped[TicketOrderStatus] = mapped_column(
        db_enum(TicketOrderStatus), default=TicketOrderStatus.PENDING
    )
    hold_expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    confirmed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    note: Mapped[Optional[str]] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)

    ticket_type: Mapped[TicketType] = relationship()
    tickets: Mapped[list["Ticket"]] = relationship(
        back_populates="order", order_by="Ticket.id"
    )


class Ticket(Base):
    """One admission. `checked_in_at` going from null to set is the single use."""

    __tablename__ = "tickets"

    id: Mapped[int] = mapped_column(primary_key=True)
    event_id: Mapped[int] = mapped_column(ForeignKey("events.id"), index=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("ticket_orders.id"), index=True)
    code: Mapped[str] = mapped_column(String(16), unique=True, index=True)
    status: Mapped[TicketStatus] = mapped_column(
        db_enum(TicketStatus), default=TicketStatus.VALID
    )
    checked_in_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    checked_in_by: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)

    order: Mapped[TicketOrder] = relationship(back_populates="tickets")


class EventPayout(Base):
    """Ticket money sent to the organiser's bank. Has the same payout columns
    as Expense, so services/payouts.py can drive both."""

    __tablename__ = "event_payouts"
    __table_args__ = (
        CheckConstraint("amount > 0", name="ck_event_payouts_amount_positive"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    event_id: Mapped[int] = mapped_column(ForeignKey("events.id"), index=True)
    title: Mapped[str] = mapped_column(String(255))
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    status: Mapped[ExpenseStatus] = mapped_column(
        db_enum(ExpenseStatus), default=ExpenseStatus.PENDING
    )
    # Failed as far as we know, but the money may have left. Keeps the amount
    # out of the balance until a retry finds out.
    outcome_unknown: Mapped[bool] = mapped_column(default=False)
    destination_bank_name: Mapped[str] = mapped_column(String(128))
    destination_bank_code: Mapped[str] = mapped_column(String(16))
    destination_account_number: Mapped[str] = mapped_column(String(32))
    destination_account_name: Mapped[str] = mapped_column(String(255))
    payout_reference: Mapped[Optional[str]] = mapped_column(
        String(64), unique=True, index=True
    )
    payout_error: Mapped[Optional[str]] = mapped_column(Text)
    raw_payout_payload: Mapped[Optional[dict]] = mapped_column(JSON)
    requested_by: Mapped[int] = mapped_column(ForeignKey("users.id"))
    paid_out_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    paid_out_by: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
