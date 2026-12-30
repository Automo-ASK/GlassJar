from fastapi import Depends, HTTPException, status
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy.orm import Session

from app.core.security import decode_token
from app.database import get_db
from app.models import Collection, Event, Expense, Member, MemberRole, RevokedToken, User

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/auth/login")

_credentials_exc = HTTPException(
    status_code=status.HTTP_401_UNAUTHORIZED,
    detail="Could not validate credentials",
    headers={"WWW-Authenticate": "Bearer"},
)


def get_token_payload(
    token: str = Depends(oauth2_scheme), db: Session = Depends(get_db)
) -> dict:
    """Decode a bearer token and reject it if malformed, expired, or revoked.

    Shared by get_current_user (needs the subject) and /auth/logout (needs the
    jti + exp to record the revocation)."""
    payload = decode_token(token)
    if payload is None:
        raise _credentials_exc
    if payload.get("sub") is None or payload.get("jti") is None:
        raise _credentials_exc
    if db.query(RevokedToken).filter(RevokedToken.jti == payload["jti"]).first():
        raise _credentials_exc
    return payload


def get_current_user(
    payload: dict = Depends(get_token_payload), db: Session = Depends(get_db)
) -> User:
    user = db.get(User, int(payload["sub"]))
    if user is None:
        raise _credentials_exc
    return user


def _membership_or_403(db: Session, community_id: int, user_id: int) -> Member:
    membership = (
        db.query(Member)
        .filter(Member.community_id == community_id, Member.user_id == user_id)
        .first()
    )
    if membership is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Not a community member"
        )
    return membership


def get_membership(
    community_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Member:
    return _membership_or_403(db, community_id, current_user.id)


def require_community_role(allowed_roles: list[MemberRole]):
    def dependency(membership: Member = Depends(get_membership)) -> Member:
        assert_role(membership, allowed_roles)
        return membership

    return dependency


def assert_role(membership: Member, allowed_roles: list[MemberRole]) -> None:
    if membership.role not in allowed_roles:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Insufficient permissions"
        )


def get_collection_context(
    collection_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> tuple[Collection, Member]:
    """Resolve a collection-scoped route to (collection, caller's membership)."""
    collection = db.get(Collection, collection_id)
    if collection is None:
        raise HTTPException(status_code=404, detail="Collection not found")
    membership = _membership_or_403(db, collection.community_id, current_user.id)
    return collection, membership


def get_own_event(
    event_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Event:
    """An event is managed only by the user who created it. Anyone else gets
    the same 404 as for an event that doesn't exist."""
    event = db.get(Event, event_id)
    if event is None or event.created_by != current_user.id:
        raise HTTPException(status_code=404, detail="Event not found")
    return event


def get_expense_context(
    expense_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> tuple[Expense, Member]:
    expense = db.get(Expense, expense_id)
    if expense is None:
        raise HTTPException(status_code=404, detail="Expense not found")
    membership = _membership_or_403(db, expense.community_id, current_user.id)
    return expense, membership
