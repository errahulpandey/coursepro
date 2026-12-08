"""Announcements, review moderation, lesson Q&A inbox, bulk email and the email log."""
from flask import abort, flash, redirect, render_template, request, url_for

from ..utils import (admin_required, back, current_user, db, ensure_course_access, form_value, get_or_404,
                     is_admin, log, notify, one, paginate, rows, scalar, scope_ids, scope_sql, send_mail, to_int)
from . import bp


def _courses():
    frag, args = scope_sql("id")
    return rows(f"SELECT id, title FROM courses WHERE 1 = 1 {frag} ORDER BY title", args)


def _check_target(course_id):
    """Instructors may only post to their own courses; site-wide posts are admin-only."""
    if course_id:
        ensure_course_access(course_id)
    elif not is_admin():
        abort(403)


def _announcement(id):
    a = get_or_404("SELECT * FROM announcements WHERE id = ?", (id,))
    _check_target(a["course_id"])
    return a


def _audience_users(course_id):
    if course_id:
        return [r[0] for r in rows("""SELECT u.id FROM users u JOIN enrollments e ON e.student_id = u.student_id
                                      WHERE e.course_id = ? AND e.status != 'Dropped' AND u.is_active = 1""",
                                   (course_id,))]
    return [r[0] for r in rows("SELECT id FROM users WHERE role = 'student' AND is_active = 1")]


# ------------------------------------------------------------------ announcements

@bp.route("/announcements", methods=["GET", "POST"])
def announcements():
    if request.method == "POST":
        title, body = form_value("title"), request.form.get("body", "").strip()
        course_id = to_int(request.form.get("course_id"), 0) or None
        _check_target(course_id)
        if not title or not body:
            flash("Title and message are required.", "error")
        else:
            db().execute("INSERT INTO announcements (course_id, title, body, author_id, pinned) VALUES (?, ?, ?, ?, ?)",
                         (course_id, title, body, current_user()["id"], 1 if request.form.get("pinned") else 0))
            link = f"/portal/course/{course_id}" if course_id else "/portal"
            audience = _audience_users(course_id)
            for uid in audience:
                # site-wide posts stay in-app only to avoid mass email; use Bulk email for that
                notify(uid, f"📣 {title}", body[:300], link, email=bool(course_id))
            log("posted announcement", title)
            db().commit()
            flash(f"Announcement published and {len(audience)} student(s) notified.", "success")
        return back(url_for("admin.announcements"))

    ids = scope_ids()
    sql = """SELECT a.*, c.title AS course_title, COALESCE(u.full_name, u.username) AS author
             FROM announcements a LEFT JOIN courses c ON c.id = a.course_id LEFT JOIN users u ON u.id = a.author_id
             WHERE 1 = 1"""
    args = []
    if ids is not None:
        frag, args = scope_sql("a.course_id")
        sql += f" AND (a.course_id IS NULL {frag.replace(' AND ', ' OR ', 1)})"
    sql += " ORDER BY a.pinned DESC, a.created_at DESC"
    page = paginate(sql, args, per_page=10)
    return render_template("admin/announcements.html", page=page, courses=_courses())


@bp.route("/announcements/<int:id>/edit", methods=["GET", "POST"])
def announcement_edit(id):
    a = _announcement(id)
    if request.method == "POST":
        course_id = to_int(request.form.get("course_id"), 0) or None
        _check_target(course_id)
        db().execute("UPDATE announcements SET title = ?, body = ?, course_id = ?, pinned = ? WHERE id = ?",
                     (form_value("title"), request.form.get("body", "").strip(), course_id,
                      1 if request.form.get("pinned") else 0, id))
        db().commit()
        flash("Announcement updated.", "success")
        return redirect(url_for("admin.announcements"))
    return render_template("admin/announcement_form.html", a=a, courses=_courses())


@bp.route("/announcements/<int:id>/delete", methods=["POST"])
def announcement_delete(id):
    _announcement(id)
    db().execute("DELETE FROM announcements WHERE id = ?", (id,))
    db().commit()
    flash("Announcement deleted.", "success")
    return back(url_for("admin.announcements"))


@bp.route("/announcements/<int:id>/pin", methods=["POST"])
def announcement_pin(id):
    _announcement(id)
    db().execute("UPDATE announcements SET pinned = 1 - pinned WHERE id = ?", (id,))
    db().commit()
    return back(url_for("admin.announcements"))


# ------------------------------------------------------------------ reviews

@bp.route("/reviews")
def reviews():
    rating = to_int(request.args.get("rating"), 0, lo=0, hi=5)
    frag, args = scope_sql("r.course_id")
    sql = f"""
        SELECT r.*, s.name, c.title FROM reviews r
        JOIN students s ON s.id = r.student_id JOIN courses c ON c.id = r.course_id WHERE 1 = 1 {frag}
    """
    if rating:
        sql += " AND r.rating = ?"
        args = args + [rating]
    sql += " ORDER BY r.created_at DESC"
    page = paginate(sql, args, per_page=15)
    sfrag, sargs = scope_sql("course_id")
    summary = {r["rating"]: r["n"] for r in rows(
        f"SELECT rating, COUNT(*) AS n FROM reviews WHERE 1 = 1 {sfrag} GROUP BY rating", sargs)}
    return render_template("admin/reviews.html", page=page, rating=rating, summary=summary)


@bp.route("/reviews/<int:id>/delete", methods=["POST"])
def review_delete(id):
    r = get_or_404("SELECT * FROM reviews WHERE id = ?", (id,))
    ensure_course_access(r["course_id"])
    db().execute("DELETE FROM reviews WHERE id = ?", (id,))
    log("removed review", f"#{id}")
    db().commit()
    flash("Review removed.", "success")
    return back(url_for("admin.reviews"))


# ------------------------------------------------------------------ lesson Q&A

QA_SQL = """
    SELECT q.*, l.title AS lesson, m.course_id, c.title AS course,
           COALESCE(u.full_name, u.username, 'Deleted user') AS author, u.role AS author_role,
           (SELECT COUNT(*) FROM questions r WHERE r.parent_id = q.id) AS replies,
           (SELECT COUNT(*) FROM questions r JOIN users ru ON ru.id = r.user_id
             WHERE r.parent_id = q.id AND ru.role IN ('admin', 'instructor')) AS staff_replies
    FROM questions q JOIN lessons l ON l.id = q.lesson_id JOIN modules m ON m.id = l.module_id
    JOIN courses c ON c.id = m.course_id LEFT JOIN users u ON u.id = q.user_id
    WHERE q.parent_id IS NULL
"""


@bp.route("/qa")
def qa():
    status = request.args.get("status", "open")
    frag, args = scope_sql("m.course_id")
    sql = f"SELECT * FROM ({QA_SQL + frag}) WHERE 1 = 1"
    if status == "open":
        sql += " AND staff_replies = 0"
    page = paginate(sql + " ORDER BY created_at DESC", args, per_page=15)
    threads = []
    for q in page.items:
        threads.append({"q": q, "replies": rows(
            """SELECT r.*, COALESCE(u.full_name, u.username, 'Deleted user') AS author, u.role AS author_role
               FROM questions r LEFT JOIN users u ON u.id = r.user_id WHERE r.parent_id = ? ORDER BY r.created_at""",
            (q["id"],))})
    open_count = scalar(f"SELECT COUNT(*) FROM ({QA_SQL + frag}) WHERE staff_replies = 0", args)
    return render_template("admin/qa.html", page=page, threads=threads, status=status, open_count=open_count)


@bp.route("/qa/<int:id>/reply", methods=["POST"])
def qa_reply(id):
    q = get_or_404(f"SELECT * FROM ({QA_SQL}) WHERE id = ?", (id,))
    ensure_course_access(q["course_id"])
    body = request.form.get("body", "").strip()
    if body:
        db().execute("INSERT INTO questions (lesson_id, parent_id, user_id, body) VALUES (?, ?, ?, ?)",
                     (q["lesson_id"], id, current_user()["id"], body[:4000]))
        if q["user_id"] and q["user_id"] != current_user()["id"]:
            notify(q["user_id"], "Your question was answered", f"On “{q['lesson']}”: {body[:200]}",
                   f"/portal/lesson/{q['lesson_id']}#qa-{id}")
        db().commit()
        flash("Reply posted.", "success")
    return back(url_for("admin.qa"))


@bp.route("/qa/<int:id>/delete", methods=["POST"])
def qa_delete(id):
    q = get_or_404("SELECT q.*, m.course_id FROM questions q JOIN lessons l ON l.id = q.lesson_id "
                   "JOIN modules m ON m.id = l.module_id WHERE q.id = ?", (id,))
    ensure_course_access(q["course_id"])
    db().execute("DELETE FROM questions WHERE id = ?", (id,))
    db().commit()
    flash("Message deleted.", "success")
    return back(url_for("admin.qa"))


# ------------------------------------------------------------------ bulk email & log

def _recipients(audience, course_id):
    if audience == "course" and course_id:
        ensure_course_access(course_id)
        return rows("""SELECT DISTINCT s.email, s.name FROM students s JOIN enrollments e ON e.student_id = s.id
                       WHERE e.course_id = ? AND e.status != 'Dropped'""", (course_id,))
    if not is_admin():
        abort(403)
    if audience == "staff":
        return rows("SELECT email, COALESCE(full_name, username) AS name FROM users "
                    "WHERE role IN ('admin', 'instructor') AND is_active = 1")
    if audience == "active":
        return rows("""SELECT DISTINCT s.email, s.name FROM students s JOIN enrollments e ON e.student_id = s.id
                       WHERE e.status = 'Active'""")
    return rows("SELECT email, name FROM students")


@bp.route("/email", methods=["GET", "POST"])
def email():
    if request.method == "POST":
        audience = request.form.get("audience", "course")
        course_id = to_int(request.form.get("course_id"), 0)
        subject, body = form_value("subject"), request.form.get("body", "").strip()
        if not subject or not body:
            flash("Subject and message are required.", "error")
            return redirect(url_for("admin.email"))
        people = [p for p in _recipients(audience, course_id) if p["email"]]
        for p in people:
            send_mail(p["email"], subject, body.replace("{name}", p["name"] or "there"))
        log("sent bulk email", f"{subject} → {len(people)} recipient(s)")
        db().commit()
        flash(f"Email queued for {len(people)} recipient(s).", "success" if people else "warning")
        return redirect(url_for("admin.email"))
    return render_template("admin/email.html", courses=_courses())


@bp.route("/email/log")
@admin_required
def email_log():
    status = request.args.get("status", "")
    sql, args = "SELECT * FROM email_log WHERE 1 = 1", []
    if status:
        sql += " AND status = ?"
        args.append(status)
    page = paginate(sql + " ORDER BY id DESC", args, per_page=25)
    counts = {r["status"]: r["n"] for r in rows("SELECT status, COUNT(*) AS n FROM email_log GROUP BY status")}
    return render_template("admin/email_log.html", page=page, status=status, counts=counts,
                           entry=one("SELECT * FROM email_log WHERE id = ?", (to_int(request.args.get("view")),)))
