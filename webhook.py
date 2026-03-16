"""BracketIQ Stripe Webhook + SendGrid PDF Delivery.

Receives Stripe checkout.session.completed events,
maps the purchased price_id to a PDF product, and
emails the PDF to the customer via SendGrid.
"""

import os
import base64
import logging
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

import stripe
from sendgrid import SendGridAPIClient
from sendgrid.helpers.mail import (
    Mail, Attachment, FileContent, FileName, FileType, Disposition,
)
from fastapi import FastAPI, Request, HTTPException

# ── Config ──────────────────────────────────────────────────
STRIPE_SECRET_KEY = os.environ["STRIPE_SECRET_KEY"]
STRIPE_WEBHOOK_SECRET = os.environ["STRIPE_WEBHOOK_SECRET"]
SENDGRID_API_KEY = os.environ["SENDGRID_API_KEY"]
FROM_EMAIL = os.environ.get("FROM_EMAIL", "picks@bracketiq.app")

stripe.api_key = STRIPE_SECRET_KEY

# ── Product mapping ─────────────────────────────────────────
PRODUCTS = {
    os.environ.get("STRIPE_PRICE_27", ""): {
        "file": "upset_special_2026.pdf",
        "name": "Upset Special",
        "subject": "Your BracketIQ 2026 Upset Special is here",
        "bullets": [
            "Top 5 upset picks ranked by model confidence",
            "Historical rhyme games for each pick",
            "Archetype matchup analysis",
        ],
    },
    os.environ.get("STRIPE_PRICE_99", ""): {
        "file": "full_bracket_2026.pdf",
        "name": "Full Bracket Intelligence",
        "subject": "Your BracketIQ 2026 Full Bracket Intelligence is here",
        "bullets": [
            "All 32 first-round matchups with win probabilities",
            "Champion pick, Final Four projections, Cinderella analysis",
            "Coaching pressure scores and deep-run paths",
        ],
    },
    os.environ.get("STRIPE_PRICE_197", ""): {
        "file": "market_edge_2026.pdf",
        "name": "Market Edge Package",
        "subject": "Your BracketIQ 2026 Market Edge Package is here",
        "bullets": [
            "Everything in Full Bracket Intelligence",
            "12 Kalshi market signals with OVER/UNDER direction",
            "Live upset alerts + tournament update emails after each round",
        ],
    },
}

PDF_DIR = Path(__file__).parent / "products"

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("bracketiq-webhook")

# ── FastAPI app ─────────────────────────────────────────────
app = FastAPI(title="BracketIQ Webhook", version="1.0")


@app.get("/health")
def health():
    return {"status": "ok", "service": "bracketiq-webhook", "products": len(PRODUCTS)}


@app.post("/webhook")
async def stripe_webhook(request: Request):
    """Handle Stripe checkout.session.completed events."""
    payload = await request.body()
    sig_header = request.headers.get("stripe-signature", "")

    try:
        event = stripe.Webhook.construct_event(
            payload, sig_header, STRIPE_WEBHOOK_SECRET
        )
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid payload")
    except stripe.error.SignatureVerificationError:
        raise HTTPException(status_code=400, detail="Invalid signature")

    if event["type"] != "checkout.session.completed":
        log.info("Ignored event type: %s", event["type"])
        return {"status": "ignored", "type": event["type"]}

    session = event["data"]["object"]

    # Extract customer email
    customer_email = (
        session.get("customer_email")
        or session.get("customer_details", {}).get("email")
    )
    if not customer_email:
        log.warning("No email in session %s", session["id"])
        return {"status": "error", "reason": "no_email"}

    # Extract price_id — try metadata first, then line items
    price_id = session.get("metadata", {}).get("price_id")
    if not price_id:
        line_items = stripe.checkout.Session.list_line_items(session["id"], limit=1)
        if line_items.data:
            price_id = line_items.data[0].price.id

    if not price_id:
        log.warning("No price_id in session %s", session["id"])
        return {"status": "error", "reason": "no_price_id"}

    product = PRODUCTS.get(price_id)
    if not product:
        log.warning("Unknown price_id %s in session %s", price_id, session["id"])
        return {"status": "error", "reason": "unknown_price", "price_id": price_id}

    # Send the PDF via email
    try:
        send_pdf_email(customer_email, product)
        log.info("Delivered %s to %s (session %s)",
                 product["file"], customer_email, session["id"])
        return {"status": "delivered", "product": product["name"], "email": customer_email}
    except Exception as e:
        log.error("SendGrid delivery failed for %s: %s", customer_email, e)
        return {"status": "error", "reason": "email_failed", "detail": str(e)}


def send_pdf_email(to_email: str, product: dict):
    """Send a branded email with the purchased PDF attached."""
    bullets_html = "".join(f"<li>{b}</li>" for b in product["bullets"])

    html_body = f"""
    <div style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif; max-width: 600px; margin: 0 auto; padding: 32px;">
        <div style="text-align: center; margin-bottom: 32px;">
            <h1 style="font-family: monospace; font-size: 24px; margin: 0;">
                Bracket<span style="color: #ff4d00;">IQ</span>
            </h1>
        </div>

        <h2 style="font-size: 20px; margin-bottom: 16px;">Your analysis is attached.</h2>

        <p style="color: #444; font-size: 16px; line-height: 1.6;">
            First Round tips off <strong>Thursday, March 19</strong>.
        </p>

        <p style="color: #444; font-size: 16px; line-height: 1.6; margin-top: 16px;">
            <strong>What's inside:</strong>
        </p>
        <ul style="color: #444; font-size: 15px; line-height: 1.8; padding-left: 20px;">
            {bullets_html}
        </ul>

        <p style="color: #444; font-size: 16px; line-height: 1.6; margin-top: 24px;">
            Questions? Reply to this email.
        </p>

        <p style="color: #444; font-size: 16px; line-height: 1.6; margin-top: 24px;">
            &mdash; The BracketIQ Model
        </p>

        <hr style="border: none; border-top: 1px solid #eee; margin: 32px 0;">
        <p style="color: #999; font-size: 12px; text-align: center;">
            BracketIQ | bracketiq.app<br>
            Predictions are probabilistic. Past performance does not guarantee future results.
        </p>
    </div>
    """

    message = Mail(
        from_email=FROM_EMAIL,
        to_emails=to_email,
        subject=product["subject"],
        html_content=html_body,
    )

    pdf_path = PDF_DIR / product["file"]
    with open(pdf_path, "rb") as f:
        pdf_data = f.read()

    attachment = Attachment(
        FileContent(base64.b64encode(pdf_data).decode()),
        FileName(product["file"]),
        FileType("application/pdf"),
        Disposition("attachment"),
    )
    message.attachment = attachment

    sg = SendGridAPIClient(SENDGRID_API_KEY)
    response = sg.send(message)

    if response.status_code not in (200, 201, 202):
        raise RuntimeError(f"SendGrid returned {response.status_code}: {response.body}")
