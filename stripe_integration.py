"""
Pyxel Oracle — Stripe Integration
"""

import os, yaml
from pathlib import Path
import stripe
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

# Read config file
def _read_config():
    config_path = Path(__file__).parent / "configs" / "model_config.yaml"
    if config_path.exists():
        with open(config_path, "r") as f:
            return yaml.safe_load(f) or {}
    return {}

_cfg = _read_config()

# Set Stripe key — reads from config file, falls back to env var
_stripe_key = ((_cfg.get("api_keys") or {}).get("stripe_secret_key", "")
               or os.getenv("STRIPE_SECRET_KEY", ""))
stripe.api_key = _stripe_key

_webhook_secret = ((_cfg.get("api_keys") or {}).get("stripe_webhook_secret", "")
                   or os.getenv("STRIPE_WEBHOOK_SECRET", ""))
WEBHOOK_SECRET = _webhook_secret

# ── Price IDs ─────────────────────────────────────────────────────────────────
PRICE_IDS = {
    "starter": "price_1TDPGRFFCnpeGnJhgpv2oGFg",   # TODO: create Starter product in Stripe dashboard, paste price_id here
    "creator": "price_1TDCAVFFCnpeGnJh5N84GrxJ",
    "studio":  "price_1TDCAtFFCnpeGnJhyQqvXnsL",
    # Legacy keys (keep for compatibility)
    "pro":     "price_1TDCAVFFCnpeGnJh5N84GrxJ",
}

PLAN_LIMITS = {
    "free":   {"diagrams": 5,     "images": 3,     "videos": 0},
    "pro":    {"diagrams": 100,   "images": 50,    "videos": 10},
    "studio": {"diagrams": 99999, "images": 99999, "videos": 100},
}

router = APIRouter(prefix="/api/stripe")


class CheckoutRequest(BaseModel):
    plan: str
    user_email: str
    success_url: str
    cancel_url: str


@router.post("/checkout")
async def create_checkout(req: CheckoutRequest):
    if req.plan not in PRICE_IDS:
        raise HTTPException(status_code=400, detail=f"Invalid plan: {req.plan}")
    price_id = PRICE_IDS.get(req.plan, "")
    if not price_id:
        raise HTTPException(status_code=400, detail=f"Plan '{req.plan}' is not yet available for purchase. Check back soon!")
    if not stripe.api_key:
        return {"checkout_url": req.success_url + "&demo=true"}
    try:
        session = stripe.checkout.Session.create(
            payment_method_types=["card"],
            line_items=[{"price": price_id, "quantity": 1}],
            mode="subscription",
            customer_email=req.user_email,
            success_url=req.success_url + "&session_id={CHECKOUT_SESSION_ID}",
            cancel_url=req.cancel_url,
            metadata={"plan": req.plan},
        )
        return {"checkout_url": session.url}
    except stripe.StripeError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/portal")
async def customer_portal(customer_id: str, return_url: str):
    session = stripe.billing_portal.Session.create(
        customer=customer_id, return_url=return_url,
    )
    return {"portal_url": session.url}


@router.post("/webhook")
async def stripe_webhook(request: Request):
    payload = await request.body()
    sig_header = request.headers.get("stripe-signature", "")
    if not WEBHOOK_SECRET:
        return {"status": "webhook secret not configured"}
    try:
        event = stripe.Webhook.construct_event(payload, sig_header, WEBHOOK_SECRET)
    except (ValueError, stripe.SignatureVerificationError) as e:
        raise HTTPException(status_code=400, detail=str(e))
    event_type = event["type"]
    data = event["data"]["object"]
    if event_type == "checkout.session.completed":
        plan = data.get("metadata", {}).get("plan", "free")
        print(f"[Stripe] New subscription: {data.get('customer_email')} -> {plan}")
    elif event_type == "customer.subscription.deleted":
        print(f"[Stripe] Cancelled: {data.get('customer')}")
    return {"status": "ok"}


def get_limits(plan: str) -> dict:
    return PLAN_LIMITS.get(plan, PLAN_LIMITS["free"])
