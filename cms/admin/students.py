import csv
import io
import re
import secrets
import sqlite3

from flask import flash, redirect, render_template, request, url_for
from werkzeug.security import generate_password_hash

from ..trash import move_to_trash
from ..utils import (admin_required, current_user, db, form_value, get_or_404, log, notify, one, paginate, rows,
                     scope_sql)
from . import bp

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


@bp.route("/students")
def students():
    q = request.args.get("q", "").strip()
    sort = request.args.get("sort", "newest")
    account = request.args.get("account", "")
    sql = """
        SELECT s.*, COUNT(e.id) AS courses_count,
               COALESCE(ROUND(AVG(CASE WHEN e.status != 'Dropped' THEN e.progress END)), 0) AS avg_progress,
               SUM(CASE WHEN e.status = 'Completed' THEN 1 ELSE 0 END) AS completed,
               (SELECT u.id FROM users u WHERE u.student_id = s.id) AS user_id
        FROM students s LEFT JOIN enrollments e ON e.student_id = s.id
        WHERE 1 = 1
    """
    args = []
    if q:
        sql += " AND (s.name LIKE ? OR s.email LIKE ? OR s.phone LIKE ?)"
        args += [f"%{q}%"] * 3
    sql += " GROUP BY s.id"
    if account == "yes":
        sql += " HAVING user_id IS NOT NULL"
    elif account == "no":
        sql += " HAVING user_id IS NULL"
    sql += {
        "name": " ORDER BY s.name COLLATE NOCASE",
        "courses": " ORDER BY courses_count DESC, s.name",
        "progress": " ORDER BY avg_progress DESC, s.name",
    }.get(sort, " ORDER BY s.id DESC")
    page = paginate(sql, args, per_page=15)
    return render_template("admin/students.html", page=page, q=q, sort=sort, account=account)


@bp.route("/students/<int:id>")
def student_detail(id):
    student = get_or_404("SELECT * FROM students WHERE id = ?", (id,))
    frag, args = scope_sql("e.course_id")
    enrolled = rows(f"""
        SELECT e.*, c.title, c.instructor, c.category, c.level FROM enrollments e
        JOIN courses c ON c.id = e.course_id WHERE e.student_id = ? {frag} ORDER BY e.enrollment_date DESC
    """, [id] + args)
    cfrag, cargs = scope_sql("id")
    available = rows(f"""
        SELECT id, title FROM courses WHERE status = 'Active' {cfrag} AND id NOT IN
            (SELECT course_id FROM enrollments WHERE student_id = ? AND status != 'Dropped')
        ORDER BY title
    """, cargs + [id])
    account = one("SELECT * FROM users WHERE student_id = ?", (id,))
    reviews = rows("SELECT r.*, c.title FROM reviews r JOIN courses c ON c.id = r.course_id "
                   "WHERE r.student_id = ? ORDER BY r.created_at DESC", (id,))
    return render_template("admin/student_detail.html", student=student, enrolled=enrolled,
                           available=available, account=account, reviews=reviews)


def _save_student(student_id=None):
    name, email, phone = form_value("name"), form_value("email").lower(), form_value("phone")
    if not EMAIL_RE.match(email):
        flash("Please enter a valid email address.", "error")
        return None
    try:
        if student_id:
            db().execute("UPDATE students SET name = ?, email = ?, phone = ? WHERE id = ?",
                         (name, email, phone, student_id))
            db().execute("UPDATE users SET email = ?, full_name = ? WHERE student_id = ?",
                         (email, name, student_id))
            log("updated student", name)
        else:
            student_id = db().execute("INSERT INTO students (name, email, phone, created_at) "
                                      "VALUES (?, ?, ?, CURRENT_TIMESTAMP)", (name, email, phone)).lastrowid
            log("added student", name)
        db().commit()
        return student_id
    except sqlite3.IntegrityError:
        db().rollback()
        flash("A student or user with that email already exists.", "error")
        return None


@bp.route("/students/new", methods=["GET", "POST"])
def student_new():
    if request.method == "POST":
        new_id = _save_student()
        if new_id:
            flash("Student added.", "success")
            return redirect(url_for("admin.student_detail", id=new_id))
        return render_template("admin/student_form.html", student=request.form, editing=False)
    return render_template("admin/student_form.html", student=None, editing=False)


@bp.route("/students/<int:id>/edit", methods=["GET", "POST"])
def student_edit(id):
    student = get_or_404("SELECT * FROM students WHERE id = ?", (id,))
    if request.method == "POST":
        if _save_student(id):
            flash("Student updated.", "success")
            return redirect(url_for("admin.student_detail", id=id))
        student = dict(student, **request.form.to_dict())
    return render_template("admin/student_form.html", student=student, editing=True)


@bp.route("/students/<int:id>/delete", methods=["POST"])
@admin_required
def student_delete(id):
    student = get_or_404("SELECT * FROM students WHERE id = ?", (id,))
    move_to_trash("student", "students", id, student["name"], current_user()["id"],
                  extra=[("users", "student_id", id)])
    db().execute("DELETE FROM enrollments WHERE student_id = ?", (id,))
    db().execute("DELETE FROM users WHERE student_id = ?", (id,))
    db().execute("DELETE FROM students WHERE id = ?", (id,))
    log("deleted student", student["name"])
    db().commit()
    flash(f"{student['name']} was moved to the trash. You can restore them from System → Trash.", "success")
    return redirect(url_for("admin.students"))


@bp.route("/students/<int:id>/create-login", methods=["POST"])
def student_create_login(id):
    student = get_or_404("SELECT * FROM students WHERE id = ?", (id,))
    if one("SELECT 1 FROM users WHERE student_id = ?", (id,)):
        flash("This student already has a portal login.", "warning")
        return redirect(url_for("admin.student_detail", id=id))
    base = re.sub(r"[^a-z0-9]", "", student["name"].lower())[:12] or "student"
    username = base
    n = 1
    while one("SELECT 1 FROM users WHERE username = ?", (username,)):
        n += 1
        username = f"{base}{n}"
    temp = secrets.token_urlsafe(6) + "7a"  # always satisfies the letters+digits policy
    try:
        db().execute("INSERT INTO users (username, email, password, full_name, role, student_id, created_at) "
                     "VALUES (?, ?, ?, ?, 'student', ?, CURRENT_TIMESTAMP)",
                     (username, student["email"], generate_password_hash(temp), student["name"], id))
        uid = one("SELECT id FROM users WHERE student_id = ?", (id,))["id"]
        notify(uid, "Welcome to the student portal", "Your account is ready. Please change your temporary password.",
               "/account", email=False)
        log("created portal login", student["name"])
        db().commit()
        flash(f"Portal login created. Username: {username} · Temporary password: {temp} "
              "(share it securely, it won't be shown again)", "success")
    except sqlite3.IntegrityError:
        db().rollback()
        flash("A user account already uses this student's email.", "error")
    return redirect(url_for("admin.student_detail", id=id))


@bp.route("/students/import", methods=["GET", "POST"])
def student_import():
    if request.method == "POST":
        file = request.files.get("file")
        if not file or not file.filename.lower().endswith(".csv"):
            flash("Please upload a .csv file.", "error")
            return redirect(url_for("admin.student_import"))
        text = file.stream.read().decode("utf-8-sig", errors="replace")
        reader = csv.DictReader(io.StringIO(text))
        fields = {f.strip().lower(): f for f in (reader.fieldnames or [])}
        if not {"name", "email"} <= set(fields):
            flash("CSV must have at least 'name' and 'email' columns (optional: 'phone').", "error")
            return redirect(url_for("admin.student_import"))

        added, skipped, errors = 0, 0, []
        for i, row in enumerate(reader, start=2):
            name = (row.get(fields["name"]) or "").strip()
            email = (row.get(fields["email"]) or "").strip().lower()
            phone = (row.get(fields.get("phone", ""), "") or "").strip() or "—"
            if not name or not EMAIL_RE.match(email):
                errors.append(f"Row {i}: missing name or invalid email")
                continue
            if one("SELECT 1 FROM students WHERE lower(email) = ?", (email,)):
                skipped += 1
                continue
            db().execute("INSERT INTO students (name, email, phone, created_at) VALUES (?, ?, ?, CURRENT_TIMESTAMP)",
                         (name, email, phone))
            added += 1
        log("imported students", f"{added} added, {skipped} skipped")
        db().commit()
        flash(f"Import finished: {added} added, {skipped} already existed, {len(errors)} invalid.",
              "success" if added else "warning")
        return render_template("admin/student_import.html", errors=errors[:50])
    return render_template("admin/student_import.html", errors=None)


@bp.route("/students/<int:id>/report")
def student_report(id):
    """Printable progress report: courses, grades, quizzes, assignments and attendance."""
    student = get_or_404("SELECT * FROM students WHERE id = ?", (id,))
    frag, args = scope_sql("e.course_id")
    courses = []
    for e in rows(f"""SELECT e.*, c.title, c.instructor FROM enrollments e JOIN courses c ON c.id = e.course_id
                      WHERE e.student_id = ? {frag} ORDER BY e.enrollment_date""", [id] + args):
        quizzes = rows("""SELECT q.title, q.pass_mark, MAX(a.percent) AS best, COUNT(a.id) AS attempts
                          FROM quizzes q LEFT JOIN quiz_attempts a ON a.quiz_id = q.id AND a.enrollment_id = ?
                          WHERE q.course_id = ? GROUP BY q.id ORDER BY q.position""", (e["id"], e["course_id"]))
        assignments = rows("""SELECT a.title, a.max_points, a.due_date, s.score, s.submitted_at
                              FROM assignments a LEFT JOIN submissions s ON s.assignment_id = a.id AND s.enrollment_id = ?
                              WHERE a.course_id = ? ORDER BY a.due_date""", (e["id"], e["course_id"]))
        att = {r["status"]: r["n"] for r in rows(
            "SELECT status, COUNT(*) AS n FROM attendance WHERE enrollment_id = ? GROUP BY status", (e["id"],))}
        sessions = one("SELECT COUNT(*) AS n FROM live_sessions WHERE course_id = ? AND starts_at <= datetime('now')",
                       (e["course_id"],))["n"]
        courses.append({"e": e, "quizzes": quizzes, "assignments": assignments, "attendance": att,
                        "sessions": sessions})
    return render_template("admin/student_report.html", student=student, courses=courses)
