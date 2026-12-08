"""Coupons and the payments ledger (admin only)."""
import re
import sqlite3

from flask import flash, redirect, render_template, request, url_for

from ..payments import mark_paid
from ..utils import (admin_required, back, db, form_value, get_or_404, log, notify_student, one, paginate, rows,
                     scalar, to_float, to_int)
from . import bp

CODE_RE = re.compile(r"^[A-Z0-9_-]{3,30}$")


def _coupon_form():
    code = form_value("code").upper().replace(" ", "")
    kind = "fixed" if request.form.get("kind") == "fixed" else "percent"
    value = to_float(request.form.get("value"))
    if not CODE_RE.match(code):
        return None, "Codes are 3–30 characters: letters, digits, - or _."
    if value <= 0 or (kind == "percent" and value > 100):
        return None, "Enter a positive value (percent discounts can't exceed 100)."
    return (code, kind, value, to_int(request.form.get("max_uses"), 0, lo=0),
            form_value("expires_at") or None, to_int(request.form.get("course_id"), 0) or None,
            1 if request.form.get("active") else 0), None


@bp.route("/coupons", methods=["GET", "POST"])
@admin_required
def coupons():
    edit = one("SELECT * FROM coupons WHERE id = ?", (to_int(request.args.get("edit")),))
    if request.method == "POST":
        data, err = _coupon_form()
        cid = to_int(request.form.get("id"))
        if err:
            flash(err, "error")
        else:
            try:
                if cid:
                    db().execute("UPDATE coupons SET code = ?, kind = ?, value = ?, max_uses = ?, expires_at = ?, "
                                 "course_id = ?, active = ? WHERE id = ?", data + (cid,))
                else:
                    db().execute("INSERT INTO coupons (code, kind, value, max_uses, expires_at, course_id, active) "
                                 "VALUES (?, ?, ?, ?, ?, ?, ?)", data)
                log("saved coupon", data[0])
                db().commit()
                flash(f"Coupon {data[0]} saved.", "success")
                return redirect(url_for("admin.coupons"))
            except sqlite3.IntegrityError:
                db().rollback()
                flash("That code already exists.", "error")
    items = rows("""SELECT k.*, c.title AS course,
                           (SELECT COALESCE(SUM(discount), 0) FROM payments p
                             WHERE p.coupon_code = k.code AND p.status = 'paid') AS saved
                    FROM coupons k LEFT JOIN courses c ON c.id = k.course_id ORDER BY k.active DESC, k.id DESC""")
    courses = rows("SELECT id, title FROM courses ORDER BY title")
    return render_template("admin/coupons.html", items=items, courses=courses, edit=edit)


@bp.route("/coupons/<int:id>/toggle", methods=["POST"])
@admin_required
def coupon_toggle(id):
    db().execute("UPDATE coupons SET active = 1 - active WHERE id = ?", (id,))
    db().commit()
    return back(url_for("admin.coupons"))


@bp.route("/coupons/<int:id>/delete", methods=["POST"])
@admin_required
def coupon_delete(id):
    c = get_or_404("SELECT * FROM coupons WHERE id = ?", (id,))
    db().execute("DELETE FROM coupons WHERE id = ?", (id,))
    log("deleted coupon", c["code"])
    db().commit()
    flash("Coupon deleted.", "success")
    return redirect(url_for("admin.coupons"))


# ------------------------------------------------------------------ payments

@bp.route("/payments")
@admin_required
def payments():
    q = request.args.get("q", "").strip()
    status = request.args.get("status", "")
    provider = request.args.get("provider", "")
    sql, args = "SELECT * FROM payments WHERE 1 = 1", []
    if q:
        sql += " AND (student_name LIKE ? OR course_title LIKE ? OR reference LIKE ? OR coupon_code LIKE ?)"
        args += [f"%{q}%"] * 4
    if status:
        sql += " AND status = ?"
        args.append(status)
    if provider:
        sql += " AND provider = ?"
        args.append(provider)
    page = paginate(sql + " ORDER BY id DESC", args, per_page=20)
    totals = {
        "paid": scalar("SELECT COALESCE(SUM(amount), 0) FROM payments WHERE status = 'paid'"),
        "pending": scalar("SELECT COALESCE(SUM(amount), 0) FROM payments WHERE status = 'pending'"),
        "refunded": scalar("SELECT COALESCE(SUM(amount), 0) FROM payments WHERE status = 'refunded'"),
        "discounts": scalar("SELECT COALESCE(SUM(discount), 0) FROM payments WHERE status = 'paid'"),
    }
    providers = [r[0] for r in rows("SELECT DISTINCT provider FROM payments WHERE provider IS NOT NULL")]
    return render_template("admin/payments.html", page=page, q=q, status=status, provider=provider,
                           totals=totals, providers=providers)


@bp.route("/payments/<int:id>/mark-paid", methods=["POST"])
@admin_required
def payment_mark_paid(id):
    p = get_or_404("SELECT * FROM payments WHERE id = ?", (id,))
    if p["status"] != "paid":
        mark_paid(id, form_value("reference") or None)
        notify_student(p["student_id"], "Payment confirmed", f"Your payment for “{p['course_title']}” was received.",
                       f"/receipt/{id}")
        log("confirmed payment", f"#{id} {p['student_name']}")
        db().commit()
        flash("Payment marked as paid.", "success")
    return back(url_for("admin.payments"))


@bp.route("/payments/<int:id>/refund", methods=["POST"])
@admin_required
def payment_refund(id):
    p = get_or_404("SELECT * FROM payments WHERE id = ?", (id,))
    if p["status"] == "paid":
        db().execute("UPDATE payments SET status = 'refunded' WHERE id = ?", (id,))
        if p["enrollment_id"]:
            db().execute("UPDATE enrollments SET payment_status = 'Refunded' WHERE id = ?", (p["enrollment_id"],))
        notify_student(p["student_id"], "Payment refunded", f"Your payment for “{p['course_title']}” was refunded.",
                       f"/receipt/{id}")
        log("refunded payment", f"#{id} {p['student_name']}")
        db().commit()
        flash("Payment marked as refunded. (Issue the actual refund in your payment provider's dashboard.)", "success")
    return back(url_for("admin.payments"))
