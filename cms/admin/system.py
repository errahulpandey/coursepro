"""Users, settings, activity log, exports and backups."""
import csv
import io
import os
import secrets
import sqlite3
import tempfile
from datetime import datetime

from flask import Response, abort, flash, redirect, render_template, request, send_file, url_for
from werkzeug.security import generate_password_hash

from ..db import DB_PATH
from ..mailer import send_email, smtp_configured
from ..payments import stripe_key
from ..trash import restore
from ..utils import (ROLES, THEMES, admin_required, choice, current_user, db, form_value, get_or_404, log,
                     one, paginate, rows, settings, to_int)
from . import bp


# ------------------------------------------------------------------ users

@bp.route("/users")
@admin_required
def users():
    q = request.args.get("q", "").strip()
    role = request.args.get("role", "")
    sql = "SELECT * FROM users WHERE 1 = 1"
    args = []
    if q:
        sql += " AND (username LIKE ? OR email LIKE ? OR full_name LIKE ?)"
        args += [f"%{q}%"] * 3
    if role in ROLES:
        sql += " AND role = ?"
        args.append(role)
    sql += " ORDER BY CASE role WHEN 'admin' THEN 0 WHEN 'instructor' THEN 1 ELSE 2 END, id"
    page = paginate(sql, args, per_page=20)
    counts = {r["role"]: r["n"] for r in rows("SELECT role, COUNT(*) AS n FROM users GROUP BY role")}
    return render_template("admin/users.html", page=page, q=q, role=role, counts=counts)


@bp.route("/users/new", methods=["GET", "POST"])
@admin_required
def user_new():
    if request.method == "POST":
        username, email = form_value("username"), form_value("email").lower()
        role = choice(form_value("role"), ("admin", "instructor"), "instructor")
        password = request.form.get("password") or secrets.token_urlsafe(6) + "7a"
        try:
            db().execute("INSERT INTO users (username, email, password, full_name, role, created_at) "
                         "VALUES (?, ?, ?, ?, ?, CURRENT_TIMESTAMP)",
                         (username, email, generate_password_hash(password), form_value("full_name"), role))
            log("created user", f"{username} ({role})")
            db().commit()
            msg = f"User {username} created."
            if not request.form.get("password"):
                msg += f" Temporary password: {password}"
            flash(msg, "success")
            return redirect(url_for("admin.users"))
        except sqlite3.IntegrityError:
            db().rollback()
            flash("Username or email already exists.", "error")
    return render_template("admin/user_form.html", user=None)


@bp.route("/users/<int:id>/edit", methods=["GET", "POST"])
@admin_required
def user_edit(id):
    user = get_or_404("SELECT * FROM users WHERE id = ?", (id,))
    if request.method == "POST":
        role = choice(form_value("role"), ROLES, user["role"])
        active = 1 if request.form.get("is_active") else 0
        if id == current_user()["id"] and (role != "admin" or not active):
            flash("You can't demote or deactivate your own account.", "error")
            return redirect(url_for("admin.user_edit", id=id))
        if role == "student" and not user["student_id"]:
            flash("Only accounts linked to a student record can have the student role.", "error")
            return redirect(url_for("admin.user_edit", id=id))
        try:
            db().execute("UPDATE users SET full_name = ?, email = ?, role = ?, is_active = ? WHERE id = ?",
                         (form_value("full_name"), form_value("email").lower(), role, active, id))
            log("updated user", f"{user['username']} → {role}{'' if active else ', inactive'}")
            db().commit()
            flash("User updated.", "success")
            return redirect(url_for("admin.users"))
        except sqlite3.IntegrityError:
            db().rollback()
            flash("That email is already in use.", "error")
    return render_template("admin/user_form.html", user=user)


@bp.route("/users/<int:id>/reset-password", methods=["POST"])
@admin_required
def user_reset_password(id):
    user = get_or_404("SELECT * FROM users WHERE id = ?", (id,))
    temp = secrets.token_urlsafe(6) + "7a"
    db().execute("UPDATE users SET password = ? WHERE id = ?", (generate_password_hash(temp), id))
    log("reset password", user["username"])
    db().commit()
    flash(f"Password for {user['username']} reset. Temporary password: {temp}", "success")
    return redirect(url_for("admin.user_edit", id=id))


@bp.route("/users/<int:id>/delete", methods=["POST"])
@admin_required
def user_delete(id):
    if id == current_user()["id"]:
        flash("You can't delete your own account.", "error")
        return redirect(url_for("admin.users"))
    user = get_or_404("SELECT * FROM users WHERE id = ?", (id,))
    db().execute("DELETE FROM users WHERE id = ?", (id,))
    log("deleted user", user["username"])
    db().commit()
    flash(f"User {user['username']} deleted (student records are kept).", "success")
    return redirect(url_for("admin.users"))


# ------------------------------------------------------------------ settings

SECRET_KEYS = ("smtp_password", "stripe_secret_key")


@bp.route("/settings", methods=["GET", "POST"])
@admin_required
def settings_page():
    if request.method == "POST":
        section = request.form.get("section", "general")
        if section == "test_email":
            to = form_value("to") or current_user()["email"]
            send_email(db(), settings(), to, f"Test email from {settings().get('site_name', 'CoursePro')}",
                       "If you can read this, outgoing email works. 🎉", sync=True)
            row = one("SELECT status, error FROM email_log ORDER BY id DESC LIMIT 1")
            if row and row["status"] == "sent":
                flash(f"Test email sent to {to}.", "success")
            elif row and row["status"] == "logged":
                flash("SMTP isn't configured, so the message was only written to the email log.", "warning")
            else:
                flash(f"Sending failed: {row['error'] if row else 'unknown error'}", "error")
            db().commit()
            return redirect(url_for("admin.settings_page", tab="email"))
        values = {}
        if section == "general":
            values = {
                "site_name": form_value("site_name") or "CoursePro",
                "tagline": form_value("tagline"),
                "currency": form_value("currency")[:4] or "₹",
                "support_email": form_value("support_email"),
                "allow_registration": "1" if request.form.get("allow_registration") else "0",
            }
        elif section == "appearance":
            values = {"theme": choice(form_value("theme"), list(THEMES), "sapphire"),
                      "color_mode": choice(form_value("color_mode"), ("dark", "light", "system"), "dark")}
        elif section == "email":
            values = {
                "smtp_host": form_value("smtp_host"),
                "smtp_port": str(to_int(request.form.get("smtp_port"), 587, lo=1, hi=65535)),
                "smtp_user": form_value("smtp_user"),
                "smtp_from": form_value("smtp_from"),
                "smtp_tls": "1" if request.form.get("smtp_tls") else "0",
                "email_notifications": "1" if request.form.get("email_notifications") else "0",
            }
        elif section == "payments":
            values = {
                "demo_payments": "1" if request.form.get("demo_payments") else "0",
                "offline_payments": "1" if request.form.get("offline_payments") else "0",
            }
        # secrets are never re-displayed: blank means "keep", the clear box removes them
        for key in SECRET_KEYS:
            if key in request.form and request.form.get(key):
                values[key] = request.form.get(key).strip()
            if request.form.get(f"clear_{key}"):
                values[key] = ""
        for k, v in values.items():
            db().execute("INSERT INTO settings (key, value) VALUES (?, ?) "
                         "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (k, v))
        log("updated settings", section)
        db().commit()
        flash("Settings saved.", "success")
        return redirect(url_for("admin.settings_page", tab=section))
    cfg = settings()
    info = {
        "db_size": round(os.path.getsize(DB_PATH) / 1024, 1),
        "tables": {t: one(f"SELECT COUNT(*) FROM {t}")[0] for t in
                   ("users", "courses", "lessons", "students", "enrollments", "quizzes", "submissions",
                    "payments", "notifications", "email_log")},
        "smtp": smtp_configured(cfg),
        "smtp_password_set": bool(cfg.get("smtp_password") or os.environ.get("SMTP_PASSWORD")),
        "stripe": bool(stripe_key()),
        "stripe_env": bool(os.environ.get("STRIPE_SECRET_KEY")),
        "secret_env": bool(os.environ.get("SECRET_KEY")),
        "debug": os.environ.get("FLASK_DEBUG", "1") == "1",
    }
    return render_template("admin/settings.html", info=info, tab=request.args.get("tab", "general"))


# ------------------------------------------------------------------ trash

@bp.route("/trash")
@admin_required
def trash():
    page = paginate("""SELECT t.*, COALESCE(u.full_name, u.username) AS deleted_by_name
                       FROM trash t LEFT JOIN users u ON u.id = t.deleted_by ORDER BY t.id DESC""", per_page=20)
    return render_template("admin/trash.html", page=page)


@bp.route("/trash/<int:id>/restore", methods=["POST"])
@admin_required
def trash_restore(id):
    result = restore(id)
    if not result:
        flash("That item is no longer in the trash.", "warning")
    else:
        item, n = result
        log("restored from trash", f"{item['entity']}: {item['label']}")
        db().commit()
        flash(f"Restored “{item['label']}” ({n} record{'s' if n != 1 else ''}).", "success")
    return redirect(url_for("admin.trash"))


@bp.route("/trash/<int:id>/purge", methods=["POST"])
@admin_required
def trash_purge(id):
    db().execute("DELETE FROM trash WHERE id = ?", (id,))
    db().commit()
    flash("Permanently deleted.", "success")
    return redirect(url_for("admin.trash"))


@bp.route("/trash/empty", methods=["POST"])
@admin_required
def trash_empty():
    n = db().execute("DELETE FROM trash").rowcount
    log("emptied trash", f"{n} item(s)")
    db().commit()
    flash(f"Trash emptied ({n} item{'s' if n != 1 else ''}).", "success")
    return redirect(url_for("admin.trash"))


@bp.route("/backup")
@admin_required
def backup():
    """Download a consistent snapshot of the SQLite database."""
    tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    tmp.close()
    src = sqlite3.connect(DB_PATH)
    dst = sqlite3.connect(tmp.name)
    with dst:
        src.backup(dst)
    src.close()
    dst.close()
    log("downloaded backup")
    db().commit()
    return send_file(tmp.name, as_attachment=True,
                     download_name=f"coursepro_backup_{datetime.now():%Y%m%d_%H%M}.db")


# ------------------------------------------------------------------ activity log

@bp.route("/activity")
@admin_required
def activity():
    q = request.args.get("q", "").strip()
    sql = "SELECT * FROM activity_log"
    args = []
    if q:
        sql += " WHERE action LIKE ? OR details LIKE ? OR username LIKE ?"
        args = [f"%{q}%"] * 3
    sql += " ORDER BY id DESC"
    return render_template("admin/activity.html", page=paginate(sql, args, per_page=30), q=q)


# ------------------------------------------------------------------ CSV export

EXPORTS = {
    "courses": ("SELECT id, title, instructor, category, level, duration, capacity, price, status, start_date, "
                "end_date, description, created_at FROM courses ORDER BY id"),
    "students": "SELECT id, name, email, phone, created_at FROM students ORDER BY id",
    "enrollments": ("SELECT e.id, s.name AS student, s.email, c.title AS course, e.status, e.progress, e.grade, "
                    "e.payment_status, e.amount, e.enrollment_date, e.completed_at, e.certificate_code "
                    "FROM enrollments e JOIN students s ON s.id = e.student_id "
                    "JOIN courses c ON c.id = e.course_id ORDER BY e.id"),
    "payments": ("SELECT id, student_name, course_title, amount, discount, coupon_code, provider, reference, status, "
                 "created_at, paid_at FROM payments ORDER BY id DESC"),
    "grades": ("SELECT s.name AS student, s.email, c.title AS course, e.status, e.progress, e.score, e.grade "
               "FROM enrollments e JOIN students s ON s.id = e.student_id JOIN courses c ON c.id = e.course_id "
               "ORDER BY c.title, s.name"),
}


@bp.route("/export/<kind>.csv")
@admin_required
def export_csv(kind):
    if kind not in EXPORTS:
        abort(404)
    cur = db().execute(EXPORTS[kind])
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow([d[0] for d in cur.description])
    writer.writerows(cur.fetchall())
    return Response("﻿" + buf.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": f"attachment; filename={kind}_{datetime.now():%Y%m%d}.csv"})


@bp.route("/import-template.csv")
def import_template():
    return Response("name,email,phone\nPriya Sharma,priya@example.com,+91 98765 43210\n", mimetype="text/csv",
                    headers={"Content-Disposition": "attachment; filename=students_template.csv"})
