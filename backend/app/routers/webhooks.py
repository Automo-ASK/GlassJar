import json
import logging

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from app.database import get_db
from app.services import payments as payments_service
from app.services.monnify import MonnifyService
from app.services.paystack import paystack_service

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/webhooks", tags=["webhooks"])


@router.post("/paystack", status_code=status.HTTP_200_OK)
async def paystack_webhook(request: Request, db: Session = Depends(get_db)):
    raw_body = await request.body()

    if not paystack_service.verify_webhook(
        raw_body,
        request.headers.get("paystack-signature"),
        request.headers.get("x-paystack-signature"),
    ):
        logger.warning("paystack webhook signature mismatch: body_len=%d", len(raw_body))
        raise HTTPException(status_code=400, detail="Invalid webhook signature")

    try:
        payload = json.loads(raw_body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return {"status": "invalid_json"}

    outcome = payments_service.handle_webhook(db, payload)
    logger.info("paystack webhook outcome: %s", outcome)
    return {"status": outcome}


@router.post("/monnify", status_code=status.HTTP_200_OK)
async def monnify_webhook(request: Request, db: Session = Depends(get_db)):
    """Dormant — kept only so a rollback to Monnify doesn't need this route
    re-added. Paystack (above) is the active payment rail."""
    raw_body = await request.body()

    signature = request.headers.get("monnify-signature")
    if signature and not MonnifyService.verify_webhook_signature(raw_body, signature):
        raise HTTPException(status_code=400, detail="Invalid webhook signature")

    try:
        json.loads(raw_body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return {"status": "invalid_json"}

    logger.info("monnify webhook received but this rail is inactive — ignoring")
    return {"status": "ignored_inactive_rail"}
