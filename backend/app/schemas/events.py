from datetime import datetime, timezone
from decimal import Decimal
from typing import Literal, Optional

from pydantic import AwareDatetime, BaseModel, EmailStr, Field, field_validator, model_validator

from app.models.enums import EventStatus, ExpenseStatus, TicketOrderStatus, TicketStatus
from app.schemas.common import Money, ORMModel

MAX_TICKETS_PER_ORDER = 10


class TicketTypeIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    price: Decimal = Field(ge=0, max_digits=10, decimal_places=2)
    quantity: int = Field(gt=0, le=100_000)

    @field_validator("name")
    @classmethod
    def name_not_blank(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("ticket type name is required")
        return v.strip()


class EventFields(BaseModel):
    title: str = Field(min_length=1, max_length=255)
    # Shown to buyers. Blank means the organiser's own name.
    organiser_name: Optional[str] = Field(default=None, max_length=255)
    description: Optional[str] = None
    venue: str = Field(min_length=1, max_length=255)
    # Timezone required: a naive "7pm" would silently be read as UTC.
    starts_at: AwareDatetime
    ends_at: Optional[AwareDatetime] = None
    capacity: Optional[int] = Field(default=None, gt=0, le=1_000_000)

    @field_validator("title", "venue")
    @classmethod
    def not_blank(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("cannot be blank")
        return v.strip()

    @model_validator(mode="after")
    def ends_after_start(self):
        if self.ends_at is not None and self.ends_at <= self.starts_at:
            raise ValueError("ends_at must be after starts_at")
        return self


def _unique_names(types: list[TicketTypeIn]) -> list[TicketTypeIn]:
    names = [t.name.lower() for t in types]
    if len(names) != len(set(names)):
        raise ValueError("ticket type names must be unique")
    return types


class EventCreateIn(EventFields):
    ticket_types: list[TicketTypeIn] = Field(min_length=1, max_length=10)

    _names = field_validator("ticket_types")(_unique_names)

    @field_validator("starts_at")
    @classmethod
    def starts_in_future(cls, v: datetime) -> datetime:
        if v <= datetime.now(timezone.utc):
            raise ValueError("starts_at must be in the future")
        return v


class TicketTypeUpdateIn(TicketTypeIn):
    id: Optional[int] = None  # omitted for a type being added


class EventUpdateIn(EventFields):
    """Full replacement of the editable fields. A past starts_at is allowed so
    an event can still be corrected (or its end pushed back) once it's on."""

    ticket_types: list[TicketTypeUpdateIn] = Field(min_length=1, max_length=10)

    _names = field_validator("ticket_types")(_unique_names)


class EventStatusIn(BaseModel):
    status: EventStatus


class TicketTypeOut(BaseModel):
    id: int
    name: str
    price: Money
    quantity: int
    sold: int
    held: int
    remaining: int


class EventOut(BaseModel):
    id: int
    title: str
    organiser_name: str
    description: Optional[str] = None
    venue: str
    starts_at: datetime
    ends_at: Optional[datetime] = None
    capacity: Optional[int] = None
    status: EventStatus
    sales_open: bool
    share_token: str
    created_at: datetime
    ticket_types: list[TicketTypeOut]
    tickets_sold: int
    checked_in: int
    revenue: Money
    # Revenue that hasn't been withdrawn, or isn't on its way to the bank.
    balance: Money
    needs_review: int


class PublicTicketTypeOut(BaseModel):
    id: int
    name: str
    price: Money
    remaining: int
    # totals[n - 1] is what a buyer pays for n tickets, Paystack's fee included.
    totals: list[Money]


class PublicEventOut(BaseModel):
    title: str
    description: Optional[str] = None
    organiser_name: str
    venue: str
    starts_at: datetime
    ends_at: Optional[datetime] = None
    status: EventStatus
    sales_open: bool
    max_per_order: int = MAX_TICKETS_PER_ORDER
    ticket_types: list[PublicTicketTypeOut]


class OrderCreateIn(BaseModel):
    ticket_type_id: int
    quantity: int = Field(ge=1, le=MAX_TICKETS_PER_ORDER)
    buyer_name: str = Field(min_length=1, max_length=255)
    buyer_email: EmailStr
    buyer_phone: Optional[str] = Field(default=None, max_length=32)

    @field_validator("buyer_name")
    @classmethod
    def name_not_blank(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("name is required")
        return v.strip()


class TicketOut(BaseModel):
    code: str
    status: TicketStatus
    checked_in_at: Optional[datetime] = None


class PublicOrderOut(BaseModel):
    order_token: str
    status: TicketOrderStatus
    # A pending order whose hold ran out. Money that still lands is honoured
    # if a seat is free, but the buyer shouldn't start a transfer now.
    hold_expired: bool
    hold_expires_at: Optional[datetime] = None
    event_title: str
    event_status: EventStatus
    event_share_token: str
    organiser_name: str
    venue: str
    starts_at: datetime
    ends_at: Optional[datetime] = None
    ticket_type_name: str
    quantity: int
    amount: Money
    buyer_name: str
    va_account_number: Optional[str] = None
    va_bank_name: Optional[str] = None
    va_expires_at: Optional[datetime] = None
    # `amount` plus Paystack's fee: exactly what the buyer must send.
    va_amount: Optional[Money] = None
    tickets: list[TicketOut]


class OrderOut(BaseModel):
    """Organiser view — includes buyer contact details and the ticket link."""

    id: int
    order_token: str
    status: TicketOrderStatus
    buyer_name: str
    buyer_email: str
    buyer_phone: Optional[str] = None
    ticket_type_name: str
    quantity: int
    amount: Money
    checked_in: int
    note: Optional[str] = None
    created_at: datetime
    confirmed_at: Optional[datetime] = None


class CheckInIn(BaseModel):
    code: str = Field(min_length=1, max_length=64)


class CheckInOut(BaseModel):
    result: Literal["admitted", "already_used", "void", "not_found"]
    code: str
    buyer_name: Optional[str] = None
    ticket_type_name: Optional[str] = None
    checked_in_at: Optional[datetime] = None


class EventPayoutIn(BaseModel):
    amount: Decimal = Field(gt=0, max_digits=12, decimal_places=2)
    destination_bank_name: str = Field(min_length=1, max_length=128)
    destination_bank_code: str = Field(min_length=1, max_length=16)
    destination_account_number: str = Field(pattern=r"^\d{10}$")
    destination_account_name: str = Field(min_length=1, max_length=255)


class EventPayoutOut(ORMModel):
    id: int
    amount: Money
    status: ExpenseStatus
    destination_bank_name: str
    destination_account_number: str
    destination_account_name: str
    payout_reference: Optional[str] = None
    payout_error: Optional[str] = None
    paid_out_at: Optional[datetime] = None
    created_at: datetime
