"""Authentication & account: login (with lockout), registration, password reset, profile,
avatar, API tokens and in-app notifications."""
import secrets
import sqlite3

from flask import (Blueprint, current_app, flash, redirect, render_template, request, session, url_for)
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from werkzeug.security import check_password_hash, generate_password_hash

from .api import hash_token
from .uploads import delete_upload, save_upload
from .utils import (current_user, db, form_value, get_or_404, home_for, log, login_required, notify, one,
                    safe_next, scalar, send_mail, setting)

bp = Blueprint("auth", __name__)

MAX_ATTEMPTS = 5
LOCK_MINUTES = 15
RESET_MAX_AGE = 3600  # seconds


# ------------------------------------------------------------------ helpers

def _start_session(user, remember=False):
    csrf = session.get("_csrf") or secrets.token_hex(16)
    session.clear()
    session["_csrf"] = csrf
    session["user_id"] = user["id"]
    session.permanent = remember
    db().execute("UPDATE users SET last_login = CURRENT_TIMESTAMP WHERE id = ?", (user["id"],))
    db().commit()


def _client_ip():
    # X-Forwarded-For is only honoured when TRUST_PROXY=1 (ProxyFix rewrites remote_addr in create_app);
    # trusting it unconditionally would let clients spoof their IP to dodge the login lockout.
    return request.remote_addr or "?"


def _locked_out(identifier):
    n = scalar(f"""SELECT COUNT(*) FROM login_attempts WHERE (identifier = ? OR ip = ?)
                   AND created_at >= datetime('now', '-{LOCK_MINUTES} minutes')""", (identifier, _client_ip()))
    return n >= MAX_ATTEMPTS


def _serializer():
    return URLSafeTimedSerializer(current_app.config["SECRET_KEY"], salt="password-reset")


def password_valid(pw):
    if len(pw) < 8:
        return "Password must be at least 8 characters."
    if not any(c.isdigit() for c in pw) or not any(c.isalpha() for c in pw):
        return "Password must contain both letters and numbers."
    return None


# ------------------------------------------------------------------ login / logout

PORTALS = {
    # portal: (roles allowed, endpoint, template, label of the other portal)
    "user": (("student",), "auth.login", "auth/login.html"),
    "admin": (("admin", "instructor"), "auth.admin_login", "auth/admin_login.html"),
}


def _handle_login(portal):
    roles, endpoint, template = PORTALS[portal]
    user = current_user()
    if user:
        if user["role"] in roles:
            return redirect(home_for(user))
        # signed in to the other portal: sign out first so the right account can log in
        session.clear()
    next_url = safe_next(request.values.get("next"))

    if request.method == "POST":
        identifier = form_value("email").lower()
        if _locked_out(identifier):
            flash(f"Too many failed attempts. Please wait {LOCK_MINUTES} minutes and try again.", "error")
            return redirect(url_for(endpoint, next=next_url))

        user = one("SELECT * FROM users WHERE lower(email) = ? OR lower(username) = ?", (identifier, identifier))
        if not user or not check_password_hash(user["password"], request.form.get("password", "")):
            db().execute("INSERT INTO login_attempts (ip, identifier) VALUES (?, ?)", (_client_ip(), identifier))
            db().commit()
            left = MAX_ATTEMPTS - scalar(f"""SELECT COUNT(*) FROM login_attempts WHERE identifier = ?
                                             AND created_at >= datetime('now', '-{LOCK_MINUTES} minutes')""",
                                         (identifier,))
            msg = "Invalid email/username or password."
            if 0 < left <= 2:
                msg += f" {left} attempt{'s' if left != 1 else ''} left before a temporary lock."
            flash(msg, "error")
            return redirect(url_for(endpoint, next=next_url))
        if not user["is_active"]:
            flash("Your account has been deactivated. Contact an administrator.", "error")
            return redirect(url_for(endpoint))
        if user["role"] not in roles:
            if portal == "user":
                flash("This is the student login. Admin and instructor accounts sign in on the admin login page.",
                      "warning")
                return redirect(url_for("auth.admin_login"))
            flash("This login is for administrators and instructors only. Students sign in here.", "warning")
            return redirect(url_for("auth.login"))

        db().execute("DELETE FROM login_attempts WHERE identifier = ?", (identifier,))
        _start_session(user, remember=portal == "user" and bool(request.form.get("remember")))
        if portal == "admin":
            log("signed in to admin console", f"from {_client_ip()}")
            db().commit()
        flash(f"Welcome back, {user['full_name'] or user['username']}!", "success")
        return redirect(next_url or home_for(user))

    return render_template(template, next=next_url)


@bp.route("/login", methods=["GET", "POST"])
def login():
    """Student / user login (student portal)."""
    return _handle_login("user")


@bp.route("/admin/login", methods=["GET", "POST"])
def admin_login():
    """Separate login for administrators and instructors (admin console)."""
    return _handle_login("admin")


@bp.route("/logout")
def logout():
    user = current_user()
    staff = bool(user and user["role"] != "student")
    session.clear()
    flash("You have been logged out.", "info")
    return redirect(url_for("auth.admin_login") if staff else url_for("public.landing"))


# ------------------------------------------------------------------ registration

@bp.route("/register", methods=["GET", "POST"])
def register():
    if current_user():
        return redirect(home_for(current_user()))
    first_user = scalar("SELECT COUNT(*) FROM users") == 0
    if setting("allow_registration") != "1" and not first_user:
        flash("Self-registration is currently disabled. Please contact the administrator.", "warning")
        return redirect(url_for("auth.login"))
    next_url = safe_next(request.values.get("next"))

    if request.method == "POST":
        full_name, username = form_value("full_name"), form_value("username")
        email, phone = form_value("email").lower(), form_value("phone")
        password = request.form.get("password", "")

        error = None
        if len(username) < 3:
            error = "Username must be at least 3 characters."
        elif password_valid(password):
            error = password_valid(password)
        elif password != request.form.get("confirm_password", ""):
            error = "Passwords do not match."
        elif not request.form.get("terms"):
            error = "Please accept the terms to continue."
        if error:
            flash(error, "error")
            return render_template("auth/register.html", form=request.form, next=next_url, first_user=first_user)

        conn = db()
        try:
            if first_user:
                cur = conn.execute("INSERT INTO users (username, email, password, full_name, role, created_at) "
                                   "VALUES (?, ?, ?, ?, 'admin', CURRENT_TIMESTAMP)",
                                   (username, email, generate_password_hash(password), full_name))
            else:
                student = one("SELECT * FROM students WHERE lower(email) = ?", (email,))
                if student and one("SELECT 1 FROM users WHERE student_id = ?", (student["id"],)):
                    raise sqlite3.IntegrityError
                if student:
                    student_id = student["id"]
                    if phone:
                        conn.execute("UPDATE students SET phone = ? WHERE id = ?", (phone, student_id))
                else:
                    student_id = conn.execute("INSERT INTO students (name, email, phone, created_at) "
                                              "VALUES (?, ?, ?, CURRENT_TIMESTAMP)",
                                              (full_name or username, email, phone or "—")).lastrowid
                cur = conn.execute("INSERT INTO users (username, email, password, full_name, role, student_id, "
                                   "created_at) VALUES (?, ?, ?, ?, 'student', ?, CURRENT_TIMESTAMP)",
                                   (username, email, generate_password_hash(password), full_name, student_id))
            conn.commit()
        except sqlite3.IntegrityError:
            conn.rollback()
            flash("That username or email is already registered.", "error")
            return render_template("auth/register.html", form=request.form, next=next_url, first_user=first_user)

        user = one("SELECT * FROM users WHERE id = ?", (cur.lastrowid,))
        _start_session(user)
        log("registered", user["role"])
        notify(user["id"], f"Welcome to {setting('site_name')}!",
               "Your account is ready. Browse the catalog to enroll in your first course.", "/catalog")
        db().commit()
        flash("Your account is ready. Welcome aboard! 🎉", "success")
        return redirect(next_url or home_for(user))

    return render_template("auth/register.html", form={}, next=next_url, first_user=first_user)


# ------------------------------------------------------------------ password reset

@bp.route("/forgot-password", methods=["GET", "POST"])
def forgot_password():
    if request.method == "POST":
        email = form_value("email").lower()
        user = one("SELECT * FROM users WHERE lower(email) = ? AND is_active = 1", (email,))
        if user:
            token = _serializer().dumps({"uid": user["id"], "h": user["password"][-12:]})
            link = url_for("auth.reset_password", token=token, _external=True)
            send_mail(user["email"], f"Reset your {setting('site_name')} password",
                      f"Hi {user['full_name'] or user['username']},\n\n"
                      f"Use the link below to choose a new password. It expires in 1 hour.\n\n{link}\n\n"
                      "If you didn't request this, you can ignore this email.")
            log("requested password reset", user["username"])
            db().commit()
        # Same response either way so emails can't be enumerated.
        flash("If that email is registered, a reset link has been sent. Check your inbox.", "info")
        return redirect(url_for("auth.login"))
    return render_template("auth/forgot.html")


@bp.route("/reset-password/<token>", methods=["GET", "POST"])
def reset_password(token):
    try:
        data = _serializer().loads(token, max_age=RESET_MAX_AGE)
    except SignatureExpired:
        flash("That reset link has expired. Please request a new one.", "error")
        return redirect(url_for("auth.forgot_password"))
    except BadSignature:
        flash("That reset link is invalid.", "error")
        return redirect(url_for("auth.forgot_password"))
    user = one("SELECT * FROM users WHERE id = ?", (data.get("uid"),))
    if not user or user["password"][-12:] != data.get("h"):
        flash("That reset link has already been used.", "error")
        return redirect(url_for("auth.forgot_password"))

    if request.method == "POST":
        pw = request.form.get("password", "")
        err = password_valid(pw) or (pw != request.form.get("confirm_password", "") and "Passwords do not match.")
        if err:
            flash(err, "error")
        else:
            db().execute("UPDATE users SET password = ? WHERE id = ?", (generate_password_hash(pw), user["id"]))
            db().execute("DELETE FROM login_attempts WHERE identifier IN (?, ?)",
                         (user["email"].lower(), user["username"].lower()))
            log("reset password via email", user["username"])
            db().commit()
            flash("Password updated. You can now log in.", "success")
            return redirect(url_for("auth.login" if user["role"] == "student" else "auth.admin_login"))
    return render_template("auth/reset.html", token=token)


# ------------------------------------------------------------------ account

@bp.route("/account", methods=["GET", "POST"])
@login_required
def account():
    user = current_user()
    student = one("SELECT * FROM students WHERE id = ?", (user["student_id"],)) if user["student_id"] else None

    if request.method == "POST":
        action = request.form.get("action")
        conn = db()
        if action == "profile":
            full_name, email = form_value("full_name"), form_value("email").lower()
            try:
                conn.execute("UPDATE users SET full_name = ?, email = ? WHERE id = ?", (full_name, email, user["id"]))
                if student:
                    conn.execute("UPDATE students SET name = ?, email = ?, phone = ? WHERE id = ?",
                                 (full_name or student["name"], email, form_value("phone") or student["phone"],
                                  student["id"]))
                conn.commit()
                flash("Profile updated.", "success")
            except sqlite3.IntegrityError:
                conn.rollback()
                flash("That email is already in use.", "error")
        elif action == "avatar":
            try:
                saved = save_upload(request.files.get("avatar"), "avatars")
                if saved:
                    delete_upload("avatars", user["avatar_path"])
                    conn.execute("UPDATE users SET avatar_path = ? WHERE id = ?", (saved[0], user["id"]))
                    conn.commit()
                    flash("Profile photo updated.", "success")
            except ValueError as exc:
                flash(str(exc), "error")
        elif action == "remove_avatar":
            delete_upload("avatars", user["avatar_path"])
            conn.execute("UPDATE users SET avatar_path = NULL WHERE id = ?", (user["id"],))
            conn.commit()
            flash("Profile photo removed.", "success")
        elif action == "password":
            new = request.form.get("new_password", "")
            if not check_password_hash(user["password"], request.form.get("current_password", "")):
                flash("Current password is incorrect.", "error")
            elif password_valid(new):
                flash(password_valid(new), "error")
            elif new != request.form.get("confirm_password", ""):
                flash("New passwords do not match.", "error")
            else:
                conn.execute("UPDATE users SET password = ? WHERE id = ?", (generate_password_hash(new), user["id"]))
                log("changed password")
                conn.commit()
                flash("Password updated successfully.", "success")
        elif action == "api_token":
            token = "cp_" + secrets.token_urlsafe(32)
            conn.execute("UPDATE users SET api_token_hash = ? WHERE id = ?", (hash_token(token), user["id"]))
            log("generated API token")
            conn.commit()
            flash(f"Your new API token (copy it now, it won't be shown again): {token}", "success")
        elif action == "revoke_token":
            conn.execute("UPDATE users SET api_token_hash = NULL WHERE id = ?", (user["id"],))
            conn.commit()
            flash("API token revoked.", "success")
        return redirect(url_for("auth.account"))

    layout = "layouts/portal.html" if user["role"] == "student" else "layouts/admin.html"
    return render_template("auth/account.html", user=user, student=student, layout=layout)


# ------------------------------------------------------------------ notifications

@bp.route("/notifications")
@login_required
def notifications():
    user = current_user()
    items = db().execute("SELECT * FROM notifications WHERE user_id = ? ORDER BY id DESC LIMIT 100",
                         (user["id"],)).fetchall()
    layout = "layouts/portal.html" if user["role"] == "student" else "layouts/admin.html"
    return render_template("auth/notifications.html", items=items, layout=layout)


@bp.route("/notifications/<int:id>")
@login_required
def notification_open(id):
    n = get_or_404("SELECT * FROM notifications WHERE id = ? AND user_id = ?", (id, current_user()["id"]))
    db().execute("UPDATE notifications SET read_at = COALESCE(read_at, CURRENT_TIMESTAMP) WHERE id = ?", (id,))
    db().commit()
    return redirect(safe_next(n["link"]) or url_for("auth.notifications"))


@bp.route("/notifications/read-all", methods=["POST"])
@login_required
def notifications_read_all():
    db().execute("UPDATE notifications SET read_at = CURRENT_TIMESTAMP WHERE user_id = ? AND read_at IS NULL",
                 (current_user()["id"],))
    db().commit()
    return redirect(safe_next(request.form.get("next")) or url_for("auth.notifications"))
