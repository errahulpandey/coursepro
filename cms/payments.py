"""Coupons, payment records and the Stripe Checkout integration (no SDK required)."""
import json
import os
import urllib.error
import urllib.parse
import urllib.request
from datetime import date

from .utils import db, one, setting

STRIPE_API = "https://api.stripe.com/v1"
ZERO_DECIMAL = {"JPY", "KRW", "VND", "CLP", "UGX", "XAF", "XOF"}
CURRENCY_CODES = {"₹": "INR", "$": "USD", "€": "EUR", "£": "GBP", "¥": "JPY", "A$": "AUD", "C$": "CAD"}


def stripe_key():
    return os.environ.get("STRIPE_SECRET_KEY") or setting("stripe_secret_key")


def currency_code():
    return CURRENCY_CODES.get(setting("currency", "₹"), "INR")


def find_coupon(code, course_id):
    """Return (coupon_row, error_message)."""
    code = (code or "").strip().upper()
    if not code:
        return None, None
    c = one("SELECT * FROM coupons WHERE upper(code) = ?", (code,))
    if not c or not c["active"]:
        return None, "That coupon code is not valid."
    if c["expires_at"] and c["expires_at"] < date.today().isoformat():
        return None, "That coupon has expired."
    if c["max_uses"] and c["used"] >= c["max_uses"]:
        return None, "That coupon has reached its usage limit."
    if c["course_id"] and c["course_id"] != course_id:
        return None, "That coupon doesn't apply to this course."
    return c, None


def apply_coupon(price, coupon):
    if not coupon:
        return price, 0.0
    if coupon["kind"] == "percent":
        discount = round(price * min(100, coupon["value"]) / 100, 2)
    else:
        discount = min(price, coupon["value"])
    return round(max(0.0, price - discount), 2), round(discount, 2)


def record_payment(enrollment_id, amount, discount, coupon_code, provider, status, reference=None):
    e = one("""SELECT e.*, s.name, c.title FROM enrollments e JOIN students s ON s.id = e.student_id
               JOIN courses c ON c.id = e.course_id WHERE e.id = ?""", (enrollment_id,))
    cur = db().execute("""
        INSERT INTO payments (enrollment_id, student_id, course_id, student_name, course_title, amount, discount,
                              coupon_code, provider, reference, status, paid_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CASE WHEN ? = 'paid' THEN CURRENT_TIMESTAMP END)
    """, (enrollment_id, e["student_id"], e["course_id"], e["name"], e["title"], amount, discount, coupon_code,
          provider, reference, status, status))
    return cur.lastrowid


def mark_paid(payment_id, reference=None):
    db().execute("UPDATE payments SET status = 'paid', paid_at = CURRENT_TIMESTAMP, "
                 "reference = COALESCE(?, reference) WHERE id = ?", (reference, payment_id))
    p = one("SELECT * FROM payments WHERE id = ?", (payment_id,))
    if p and p["enrollment_id"]:
        db().execute("UPDATE enrollments SET payment_status = 'Paid' WHERE id = ?", (p["enrollment_id"],))
    return p


# ------------------------------------------------------------------ Stripe

def _stripe(method, path, data=None):
    body = urllib.parse.urlencode(data or {}).encode() if data else None
    req = urllib.request.Request(STRIPE_API + path, data=body, method=method,
                                 headers={"Authorization": f"Bearer {stripe_key()}"})
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        detail = json.loads(exc.read() or b"{}").get("error", {}).get("message", str(exc))
        raise RuntimeError(f"Stripe error: {detail}") from exc


def stripe_create_session(payment_id, title, amount, email, success_url, cancel_url):
    code = currency_code()
    unit = int(round(amount)) if code in ZERO_DECIMAL else int(round(amount * 100))
    session = _stripe("POST", "/checkout/sessions", {
        "mode": "payment",
        "success_url": success_url + ("&" if "?" in success_url else "?") + "session_id={CHECKOUT_SESSION_ID}",
        "cancel_url": cancel_url,
        "customer_email": email or "",
        "client_reference_id": str(payment_id),
        "line_items[0][quantity]": 1,
        "line_items[0][price_data][currency]": code.lower(),
        "line_items[0][price_data][unit_amount]": unit,
        "line_items[0][price_data][product_data][name]": title,
    })
    db().execute("UPDATE payments SET reference = ? WHERE id = ?", (session["id"], payment_id))
    return session["url"]


def stripe_verify(session_id):
    """Return (payment_id, paid) for a completed Checkout session."""
    s = _stripe("GET", f"/checkout/sessions/{urllib.parse.quote(session_id)}")
    return int(s.get("client_reference_id") or 0), s.get("payment_status") == "paid"
