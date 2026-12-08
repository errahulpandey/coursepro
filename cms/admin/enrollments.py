from flask import flash, render_template, request, url_for

from ..payments import record_payment
from ..utils import (ENROLLMENT_STATUSES, PAYMENT_STATUSES, back, choice, create_enrollment, db,
                     ensure_course_access, finalize_completion, form_value, get_or_404, log, notify_student,
                     paginate, promote_waitlist, recalc_grade, rows, scope_sql, to_int)
from . import bp


def _paid(enrollment):
    """Record a manual payment + receipt when staff mark an enrollment as paid."""
    pid = record_payment(enrollment["id"], enrollment["amount"] or 0, 0, None, "manual", "paid")
    notify_student(enrollment["student_id"], "Payment received",
                   f"We've recorded your payment of {enrollment['amount'] or 0:g}. Thank you!", f"/receipt/{pid}")


def _scoped_ids(ids):
    """Only enrollments in courses the current user may manage."""
    if not ids:
        return []
    frag, args = scope_sql("course_id")
    marks = ",".join("?" * len(ids))
    return [r["id"] for r in rows(f"SELECT id FROM enrollments WHERE id IN ({marks}) {frag}", ids + args)]



@bp.route("/enrollments", methods=["GET", "POST"])
def enrollments():
    if request.method == "POST":
        ensure_course_access(to_int(request.form.get("course_id")))
        if create_enrollment(request.form.get("student_id"), request.form.get("course_id")):
            flash("Student enrolled successfully!", "success")
        return back(url_for("admin.enrollments"))

    q = request.args.get("q", "").strip()
    status = request.args.get("status", "")
    payment = request.args.get("payment", "")
    course_id = request.args.get("course", "")

    sql = """
        SELECT e.*, s.name, s.email, c.title FROM enrollments e
        JOIN students s ON s.id = e.student_id JOIN courses c ON c.id = e.course_id WHERE 1 = 1
    """
    frag, args = scope_sql("e.course_id")
    sql += frag
    if q:
        sql += " AND (s.name LIKE ? OR c.title LIKE ? OR e.certificate_code LIKE ?)"
        args += [f"%{q}%"] * 3
    if status in ENROLLMENT_STATUSES:
        sql += " AND e.status = ?"
        args.append(status)
    if payment in PAYMENT_STATUSES:
        sql += " AND e.payment_status = ?"
        args.append(payment)
    if course_id:
        sql += " AND e.course_id = ?"
        args.append(course_id)
    sql += " ORDER BY e.enrollment_date DESC, e.id DESC"

    page = paginate(sql, args, per_page=20)
    students = rows("SELECT id, name FROM students ORDER BY name")
    cfrag, cargs = scope_sql("c.id")
    courses = rows(f"""
        SELECT c.id, c.title, c.capacity, c.status, c.price,
            (SELECT COUNT(*) FROM enrollments e WHERE e.course_id = c.id AND e.status != 'Dropped') AS taken
        FROM courses c WHERE 1 = 1 {cfrag} ORDER BY c.title
    """, cargs)
    efrag, eargs = scope_sql("course_id")
    counts = {r["status"]: r["n"] for r in rows(
        f"SELECT status, COUNT(*) AS n FROM enrollments WHERE 1 = 1 {efrag} GROUP BY status", eargs)}
    return render_template("admin/enrollments.html", page=page, students=students, courses=courses,
                           q=q, status=status, payment=payment, course_id=course_id, counts=counts)


@bp.route("/enrollments/<int:id>/update", methods=["POST"])
def enrollment_update(id):
    old = get_or_404("SELECT * FROM enrollments WHERE id = ?", (id,))
    ensure_course_access(old["course_id"])
    status = choice(form_value("status"), ENROLLMENT_STATUSES, "Active")
    payment = choice(form_value("payment_status"), PAYMENT_STATUSES, "Pending")
    progress = to_int(request.form.get("progress"), 0, lo=0, hi=100)
    if status == "Completed":
        progress = 100
    grade = form_value("grade")[:5] or None
    manual = 1 if grade and grade != old["grade"] else (old["grade_manual"] if grade else 0)
    db().execute("UPDATE enrollments SET status = ?, progress = ?, grade = ?, grade_manual = ?, payment_status = ? "
                 "WHERE id = ?", (status, progress, grade, manual, payment, id))
    if not manual:
        recalc_grade(id)
    if status == "Completed":
        finalize_completion(id)
    if payment == "Paid" and old["payment_status"] != "Paid":
        _paid(old)
    if status == "Dropped" and old["status"] != "Dropped":
        promote_waitlist(old["course_id"])
    log("updated enrollment", f"#{id} → {status}, {progress}%, {payment}")
    db().commit()
    flash("Enrollment updated.", "success")
    return back(url_for("admin.enrollments"))


@bp.route("/enrollments/<int:id>/delete", methods=["POST"])
def enrollment_delete(id):
    e = get_or_404("SELECT * FROM enrollments WHERE id = ?", (id,))
    ensure_course_access(e["course_id"])
    db().execute("DELETE FROM enrollments WHERE id = ?", (id,))
    promote_waitlist(e["course_id"])
    log("removed enrollment", f"#{id}")
    db().commit()
    flash("Enrollment removed.", "success")
    return back(url_for("admin.enrollments"))


@bp.route("/enrollments/bulk", methods=["POST"])
def enrollment_bulk():
    ids = _scoped_ids([to_int(i) for i in request.form.getlist("ids") if to_int(i)])
    action = request.form.get("bulk_action", "")
    if not ids:
        flash("Select at least one enrollment.", "warning")
        return back(url_for("admin.enrollments"))
    marks = ",".join("?" * len(ids))
    affected = [r["course_id"] for r in rows(f"SELECT DISTINCT course_id FROM enrollments WHERE id IN ({marks})", ids)]
    if action == "mark_paid":
        for e in rows(f"SELECT * FROM enrollments WHERE id IN ({marks}) AND payment_status = 'Pending'", ids):
            _paid(e)
        db().execute(f"UPDATE enrollments SET payment_status = 'Paid' WHERE id IN ({marks}) "
                     "AND payment_status = 'Pending'", ids)
    elif action == "complete":
        db().execute(f"UPDATE enrollments SET status = 'Completed', progress = 100 WHERE id IN ({marks})", ids)
        for i in ids:
            finalize_completion(i)
    elif action == "drop":
        db().execute(f"UPDATE enrollments SET status = 'Dropped' WHERE id IN ({marks})", ids)
    elif action == "delete":
        db().execute(f"DELETE FROM enrollments WHERE id IN ({marks})", ids)
    else:
        flash("Choose a bulk action.", "warning")
        return back(url_for("admin.enrollments"))
    if action in ("drop", "delete"):
        for cid in affected:
            promote_waitlist(cid)
    log("bulk enrollment action", f"{action} × {len(ids)}")
    db().commit()
    flash(f"Applied to {len(ids)} enrollment{'s' if len(ids) != 1 else ''}.", "success")
    return back(url_for("admin.enrollments"))
