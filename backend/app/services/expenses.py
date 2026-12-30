from datetime import datetime, timezone
from typing import Optional

from sqlalchemy.orm import Session

from app.core.errors import ConflictError, InvalidInputError, NotFoundError
from app.core.money import to_money
from app.models import Expense, ExpenseStatus, LedgerEntry, Member
from app.schemas.expenses import ExpenseCreateIn
from app.services import audit, ledger, payouts
from app.services.payouts import PayoutKind


def _now() -> datetime:
    return datetime.now(timezone.utc)


def get_expense(db: Session, expense_id: int) -> Expense:
    expense = db.get(Expense, expense_id)
    if expense is None:
        raise NotFoundError("Expense not found")
    return expense


def _check_balance(db: Session, expense: Expense) -> None:
    balance = ledger.get_balance(db, expense.community_id)
    if expense.amount > balance:
        raise InvalidInputError(
            f"Insufficient treasury balance ({balance}) for this payout"
        )


def _was_reversed(db: Session, expense: Expense) -> bool:
    return (
        db.query(LedgerEntry.id)
        .filter(
            LedgerEntry.reference_type == "expense_reversal",
            LedgerEntry.reference_id == expense.id,
        )
        .first()
        is not None
    )


def _check_retry(db: Session, expense: Expense) -> None:
    # The ledger allows one debit per expense, so a returned one is finished.
    if _was_reversed(db, expense):
        raise ConflictError(
            "The bank returned this payout. Create a new expense to send it again"
        )
    _check_balance(db, expense)


def _record_paid(db: Session, actor_user_id: int, expense: Expense) -> None:
    ledger.record_debit(
        db,
        community_id=expense.community_id,
        amount=expense.amount,
        reference_type="expense",
        reference_id=expense.id,
        description=f"Expense payout: {expense.title} ({expense.payout_reference})",
    )
    audit.log(
        db,
        community_id=expense.community_id,
        actor_user_id=actor_user_id,
        action="expense_paid_out",
        entity_type="expense",
        entity_id=expense.id,
        data={
            "payout_reference": expense.payout_reference,
            "manual": expense.manual_payout,
        },
    )


def _record_reversed(db: Session, expense: Expense) -> None:
    """A payout we had recorded as sent came back: return it to the treasury."""
    expense.payout_error = (
        "The bank returned this payout and the money is back in the treasury. "
        "Create a new expense to send it again."
    )
    ledger.record_credit(
        db,
        community_id=expense.community_id,
        amount=expense.amount,
        reference_type="expense_reversal",
        reference_id=expense.id,
        description=f"Payout returned: {expense.title} ({expense.payout_reference})",
    )
    audit.log(
        db,
        community_id=expense.community_id,
        actor_user_id=expense.requested_by,
        action="expense_payout_reversed",
        entity_type="expense",
        entity_id=expense.id,
        data={"payout_reference": expense.payout_reference},
    )


PAYOUT = PayoutKind(
    model=Expense,
    prefix="glassjar-exp-",
    check_retry=_check_retry,
    on_paid=_record_paid,
    on_reversed=_record_reversed,
)


async def create_expense(db: Session, actor: Member, data: ExpenseCreateIn) -> Expense:
    expense = Expense(
        community_id=actor.community_id,
        collection_id=data.collection_id,
        title=data.title.strip(),
        amount=to_money(data.amount),
        category=data.category,
        receipt_url=data.receipt_url,
        requested_by=actor.user_id,
        destination_bank_name=data.destination_bank_name,
        destination_bank_code=data.destination_bank_code,
        destination_account_number=data.destination_account_number,
        destination_account_name=data.destination_account_name,
    )
    db.add(expense)
    db.flush()
    audit.log(
        db,
        community_id=actor.community_id,
        actor_user_id=actor.user_id,
        action="expense_created",
        entity_type="expense",
        entity_id=expense.id,
        data={"amount": float(expense.amount)},
    )
    db.commit()
    db.refresh(expense)

    try:
        _check_balance(db, expense)
    except InvalidInputError as exc:
        expense.status = ExpenseStatus.FAILED
        expense.payout_error = exc.detail
        db.commit()
        db.refresh(expense)
        return expense

    return await payouts.send(db, PAYOUT, actor.user_id, expense)


async def retry_payout(db: Session, actor: Member, expense: Expense) -> Expense:
    return await payouts.retry(db, PAYOUT, actor.user_id, expense.id)


def mark_paid_manually(
    db: Session, actor: Member, expense: Expense, payout_reference: str
) -> Expense:
    """Fallback for when the automated transfer can't be used (e.g.
    disbursement isn't enabled on this account yet) — the treasurer sent the
    money themselves and is just recording proof of it."""
    expense = payouts.lock(db, PAYOUT, expense.id)
    if expense.status not in (ExpenseStatus.FAILED, ExpenseStatus.PENDING):
        raise ConflictError("Only a pending or failed expense can be recorded manually")
    if _was_reversed(db, expense):
        raise ConflictError(
            "The bank returned this payout. Create a new expense to record it"
        )
    _check_balance(db, expense)
    expense.manual_payout = True
    expense.payout_error = None
    expense.payout_reference = payout_reference
    expense.status = ExpenseStatus.PAID_OUT
    expense.paid_out_at = _now()
    expense.paid_out_by = actor.user_id
    _record_paid(db, actor.user_id, expense)
    db.commit()
    db.refresh(expense)
    return expense


def list_expenses(
    db: Session, community_id: int, status: Optional[ExpenseStatus] = None
) -> list[Expense]:
    query = db.query(Expense).filter(Expense.community_id == community_id)
    if status is not None:
        query = query.filter(Expense.status == status)
    return query.order_by(Expense.created_at.desc()).all()
