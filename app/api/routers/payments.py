from __future__ import annotations

from fastapi import APIRouter, Header, Request

from app.api.deps import ClaimsDep, ContainerDep
from app.api.schemas import CheckoutOut

router = APIRouter(tags=["payments"])


@router.post("/payments/create-order")
async def create_order(booking_id: str, request: Request, claims: ClaimsDep, c: ContainerDep) -> CheckoutOut:
    order = await c.payments.create_order(claims.user_id, booking_id)
    return CheckoutOut(
        payment_id=order.payment_id,
        provider_order_id=order.provider_order_id,
        amount_paise=order.amount_paise,
        currency=order.currency,
        key_id=request.app.state.razorpay_key_id,
    )


@router.post("/webhooks/razorpay", include_in_schema=False)
async def razorpay_webhook(
    request: Request,
    c: ContainerDep,
    x_razorpay_signature: str = Header(default=""),
    x_razorpay_event_id: str = Header(default=""),
) -> dict[str, str]:
    raw = await request.body()  # verify the RAW body before parsing (Tech Spec 1.5)
    result = await c.payments.handle_webhook(raw, x_razorpay_signature, x_razorpay_event_id)
    return {"result": result}
