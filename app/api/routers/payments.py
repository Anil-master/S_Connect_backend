from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Header, Query, Request

from app.api.deps import ClaimsDep, ContainerDep
from app.api.docs import errors
from app.api.schemas import CheckoutOut

router = APIRouter(tags=["payments"])


@router.post(
    "/payments/create-order",
    response_model=CheckoutOut,
    summary="Create the checkout order for an accepted booking",
    description=(
        "**Who:** the booking's customer. **Requires** status `ACCEPTED_AWAITING_PAYMENT` and the "
        "payment deadline not passed (`409` otherwise). Creates a Razorpay order for the server-side "
        "amount; calling again returns the same open order. The booking is confirmed only by the signed "
        "`payment.captured` webhook, never by the app. **Locally:** use "
        "`POST /api/v1/dev/bookings/{booking_id}/simulate-payment` instead of the checkout SDK."
    ),
    responses=errors(400, 401, 404, 409),
)
async def create_order(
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
