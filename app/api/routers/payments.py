from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Header, Query, Request

from app.api.deps import ClaimsDep, ContainerDep
from app.api.docs import Tag, doc, errors
from app.api.schemas import CheckoutOut

router = APIRouter(tags=[Tag.PAYMENTS])


@router.post(
    "/payments/create-order",
    response_model=CheckoutOut,
    summary="[Customer] Create a checkout order",
    description=doc(
        "the booking's customer.",
        "booking is `ACCEPTED_AWAITING_PAYMENT` and the payment deadline has not passed.",
        "a Razorpay order for the server-computed amount (the same open order if called again); the "
        "booking is confirmed only by the payment webhook "
        "(locally: `POST /dev/bookings/{id}/simulate-payment`).",
    ),
    responses=errors(
        400,
        401,
        404,
        409,
        why={409: "Booking is not awaiting payment, or the deadline passed (`INVALID_STATE`)"},
    ),
)
async def create_checkout_order(
    request: Request,
    claims: ClaimsDep,
    c: ContainerDep,
    booking_id: Annotated[str, Query(description="Booking to pay for", examples=["4a7d2b811b5c3f16"])],
) -> CheckoutOut:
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
