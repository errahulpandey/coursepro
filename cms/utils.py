"""Shared helpers: DB access, auth & scoping, CSRF, settings, pagination, notifications,
enrollment/progress/grade logic and template helpers."""
import math
import re
import secrets
from datetime import datetime, timedelta, timezone
from functools import wraps
from urllib.parse import parse_qs, urlparse

from flask import abort, flash, g, redirect, request, session, url_for
from markupsafe import Markup, escape

from .db import get_connection, new_certificate_code

CATEGORIES = ["General", "Programming", "Data Science", "Design", "Business",
              "Marketing", "Language", "Mathematics", "Science"]
LEVELS = ["Beginner", "Intermediate", "Advanced"]
COURSE_STATUSES = ["Active", "Draft", "Archived"]
ENROLLMENT_STATUSES = ["Active", "Completed", "Dropped"]
PAYMENT_STATUSES = ["Paid", "Pending", "Refunded", "Free"]
ATTENDANCE_STATUSES = ["Present", "Late", "Absent", "Excused"]
ROLES = ["admin", "instructor", "student"]
STAFF_ROLES = ("admin", "instructor")

THEMES = {
    "sapphire": {"label": "Sapphire", "primary": "#1e40af", "accent": "#f97316"},
    "royal": {"label": "Royal Purple", "primary": "#6d28d9", "accent": "#06b6d4"},
    "lagoon": {"label": "Lagoon", "primary": "#0f766e", "accent": "#f43f5e"},
    "emerald": {"label": "Emerald", "primary": "#059669", "accent": "#f59e0b"},
    "ocean": {"label": "Ocean", "primary": "#2563eb", "accent": "#06b6d4"},
    "indigo": {"label": "Indigo", "primary": "#4f46e5", "accent": "#ec4899"},
    "violet": {"label": "Violet", "primary": "#7c3aed", "accent": "#f97316"},
    "rose": {"label": "Rose", "primary": "#e11d48", "accent": "#8b5cf6"},
    "amber": {"label": "Sunset", "primary": "#ea580c", "accent": "#0ea5e9"},
    "crimson": {"label": "Crimson", "primary": "#b91c1c", "accent": "#facc15"},
    "slate": {"label": "Graphite", "primary": "#334155", "accent": "#10b981"},
}


def utcnow():
    """Naive UTC now (matches SQLite CURRENT_TIMESTAMP values)."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


# ------------------------------------------------------------------ database

def db():
    if "db" not in g:
        g.db = get_connection()
    return g.db


def close_db(_exc=None):
    conn = g.pop("db", None)
    if conn is not None:
        conn.close()


def one(sql, args=()):
    return db().execute(sql, args).fetchone()


def scalar(sql, args=()):
    row = db().execute(sql, args).fetchone()
    return row[0] if row else None


def rows(sql, args=()):
    return db().execute(sql, args).fetchall()


def get_or_404(sql, args):
    row = one(sql, args)
    if row is None:
        abort(404)
    return row


# ------------------------------------------------------------------ settings

def settings():
    if "settings" not in g:
        g.settings = {r["key"]: r["value"] for r in rows("SELECT key, value FROM settings")}
    return g.settings


def setting(key, default=""):
    return settings().get(key, default)


# ------------------------------------------------------------------ auth

def current_user():
    if "user" not in g:
        g.user = None
        if "user_id" in session:
            g.user = one("SELECT * FROM users WHERE id = ?", (session["user_id"],))
    return g.user


def is_staff():
    u = current_user()
    return bool(u and u["role"] in STAFF_ROLES)


def is_admin():
    u = current_user()
    return bool(u and u["role"] == "admin")


def home_for(user):
    if user is None:
        return url_for("public.landing")
    return url_for("portal.home") if user["role"] == "student" else url_for("admin.dashboard")


def safe_next(target):
    """Only allow redirects to local paths."""
    if target and target.startswith("/") and not target.startswith("//") and urlparse(target).netloc == "":
        return target
    return None


def role_required(*allowed):
    def decorator(func):
        @wraps(func)
        def wrapper(*args, **kwargs):
            user = current_user()
            login_page = "auth.admin_login" if request.path.startswith("/admin") else "auth.login"
            if user is None:
                flash("Please log in to continue.", "warning")
                return redirect(url_for(login_page, next=request.full_path.rstrip("?")))
            if not user["is_active"]:
                session.clear()
                flash("Your account has been deactivated.", "error")
                return redirect(url_for(login_page))
            if allowed and user["role"] not in allowed:
                abort(403)
            return func(*args, **kwargs)
        return wrapper
    return decorator


login_required = role_required()
staff_required = role_required(*STAFF_ROLES)
admin_required = role_required("admin")
student_required = role_required("student")


def guard(*allowed):
    """Same checks as role_required, usable from a blueprint's before_request."""
    @role_required(*allowed)
    def _ok():
        return None
    return _ok()


# ------------------------------------------------------------------ instructor scoping

def scope_ids():
    """Course ids an instructor may manage; None means unrestricted (admins)."""
    if "scope_ids" not in g:
        u = current_user()
        if u and u["role"] == "instructor":
            g.scope_ids = [r[0] for r in rows("SELECT id FROM courses WHERE instructor_id = ?", (u["id"],))]
        else:
            g.scope_ids = None
    return g.scope_ids


def scope_sql(column):
    """SQL fragment + args restricting `column` (a course id column) to the current scope."""
    ids = scope_ids()
    if ids is None:
        return "", []
    if not ids:
        return " AND 0", []
    return f" AND {column} IN ({','.join('?' * len(ids))})", list(ids)


def ensure_course_access(course_id):
    ids = scope_ids()
    if ids is not None and int(course_id) not in ids:
        abort(403)


# ------------------------------------------------------------------ CSRF

def csrf_token():
    if "_csrf" not in session:
        session["_csrf"] = secrets.token_hex(16)
    return session["_csrf"]


def check_csrf():
    if request.method == "POST" and not request.path.startswith("/api/"):
        token = request.form.get("_csrf")
        if not token or not secrets.compare_digest(token, session.get("_csrf", "")):
            flash("Your session expired. Please try again.", "error")
            return redirect(request.referrer or url_for("public.landing"))
    return None


# ------------------------------------------------------------------ activity, notifications, email

def log(action, details=""):
    u = current_user()
    db().execute("INSERT INTO activity_log (user_id, username, action, details) VALUES (?, ?, ?, ?)",
                 (u["id"] if u else None, u["username"] if u else "system", action, details))


def send_mail(to, subject, body):
    from .mailer import send_email
    send_email(db(), settings(), to, subject, body)


def notify(user_id, title, body="", link=None, email=True):
    """Create an in-app notification and (optionally) email the user."""
    if not user_id:
        return
    db().execute("INSERT INTO notifications (user_id, title, body, link) VALUES (?, ?, ?, ?)",
                 (user_id, title, body, link))
    if email and setting("email_notifications", "1") == "1":
        u = one("SELECT email, full_name, username, is_active FROM users WHERE id = ?", (user_id,))
        if u and u["is_active"]:
            url = (request.host_url.rstrip("/") + link) if link and link.startswith("/") else ""
            send_mail(u["email"], f"{title} · {setting('site_name')}",
                      f"Hi {u['full_name'] or u['username']},\n\n{body}\n\n{url}\n\n— {setting('site_name')}")


def user_for_student(student_id):
    r = one("SELECT id FROM users WHERE student_id = ?", (student_id,))
    return r["id"] if r else None


def notify_student(student_id, title, body="", link=None, email=True):
    notify(user_for_student(student_id), title, body, link, email)


def course_staff_ids(course_id):
    """Instructor of the course, or all admins when none is assigned."""
    c = one("SELECT instructor_id FROM courses WHERE id = ?", (course_id,))
    if c and c["instructor_id"]:
        return [c["instructor_id"]]
    return [r[0] for r in rows("SELECT id FROM users WHERE role = 'admin' AND is_active = 1")]


# ------------------------------------------------------------------ form helpers

def form_value(name, default=""):
    return (request.form.get(name) or default).strip()


def to_int(value, default=0, lo=None, hi=None):
    try:
        n = int(float(value))
    except (TypeError, ValueError):
        return default
    if lo is not None:
        n = max(lo, n)
    if hi is not None:
        n = min(hi, n)
    return n


def to_float(value, default=0.0):
    try:
        return max(0.0, float(value))
    except (TypeError, ValueError):
        return default


def choice(value, options, default):
    return value if value in options else default


def back(default):
    return redirect(safe_next(request.form.get("next")) or default)


# ------------------------------------------------------------------ pagination

class Page:
    def __init__(self, items, page, per_page, total):
        self.items = items
        self.page = page
        self.per_page = per_page
        self.total = total
        self.pages = max(1, math.ceil(total / per_page))
        self.has_prev = page > 1
        self.has_next = page < self.pages
        self.start = 0 if total == 0 else (page - 1) * per_page + 1
        self.end = min(total, page * per_page)

    def window(self, size=2):
        lo, hi = max(1, self.page - size), min(self.pages, self.page + size)
        return range(lo, hi + 1)


def paginate(sql, args=(), per_page=15):
    page = to_int(request.args.get("page"), 1, lo=1)
    total = scalar(f"SELECT COUNT(*) FROM ({sql})", args)
    pages = max(1, math.ceil(total / per_page))
    page = min(page, pages)
    items = rows(f"{sql} LIMIT ? OFFSET ?", tuple(args) + (per_page, (page - 1) * per_page))
    return Page(items, page, per_page, total)


def url_with(**changes):
    """Current URL with some query args replaced (used by pagination & filters)."""
    args = request.args.to_dict()
    args.update(changes)
    args = {k: v for k, v in args.items() if v not in (None, "")}
    return url_for(request.endpoint, **(request.view_args or {}), **args)


# ------------------------------------------------------------------ enrollment logic

def seats_taken(course_id):
    return scalar("SELECT COUNT(*) FROM enrollments WHERE course_id = ? AND status != 'Dropped'", (course_id,))


def has_completed(student_id, course_id):
    return bool(one("SELECT 1 FROM enrollments WHERE student_id = ? AND course_id = ? AND status = 'Completed'",
                    (student_id, course_id)))


def create_enrollment(student_id, course_id, self_service=False, amount=None, payment_status=None, quiet=False):
    """Validate and create (or re-activate) an enrollment. Returns enrollment id or None."""
    say = (lambda *a: None) if quiet else flash
    course = one("SELECT * FROM courses WHERE id = ?", (course_id,))
    student = one("SELECT * FROM students WHERE id = ?", (student_id,))
    if not course or not student:
        say("Please choose a valid student and course.", "error")
        return None
    if self_service and course["status"] != "Active":
        say("This course is not open for enrollment.", "error")
        return None
    if self_service and course["prerequisite_id"] and not has_completed(student_id, course["prerequisite_id"]):
        pre = one("SELECT title FROM courses WHERE id = ?", (course["prerequisite_id"],))
        say(f"You need to complete “{pre['title'] if pre else 'the prerequisite course'}” first.", "warning")
        return None

    existing = one("SELECT * FROM enrollments WHERE student_id = ? AND course_id = ?", (student_id, course_id))
    if existing and existing["status"] != "Dropped":
        say(f"{'You are' if self_service else 'That student is'} already enrolled in this course.", "warning")
        return None
    if course["capacity"] and seats_taken(course_id) >= course["capacity"]:
        say(f"“{course['title']}” is full ({course['capacity']} seats).", "error")
        return None

    price = (course["price"] or 0) if amount is None else amount
    payment = payment_status or ("Free" if price <= 0 else "Pending")
    if existing:
        db().execute("UPDATE enrollments SET status = 'Active', payment_status = ?, amount = ?, "
                     "enrollment_date = CURRENT_TIMESTAMP WHERE id = ?", (payment, price, existing["id"]))
        enrollment_id = existing["id"]
    else:
        enrollment_id = db().execute(
            "INSERT INTO enrollments (student_id, course_id, status, progress, payment_status, amount) "
            "VALUES (?, ?, 'Active', 0, ?, ?)", (student_id, course_id, payment, price)).lastrowid
    db().execute("DELETE FROM waitlist WHERE student_id = ? AND course_id = ?", (student_id, course_id))
    log("enrolled", f"{student['name']} → {course['title']}")
    if not self_service:
        notify_student(student_id, "You've been enrolled", f"You now have access to “{course['title']}”.",
                       f"/portal/course/{course_id}")
    db().commit()
    return enrollment_id


def promote_waitlist(course_id):
    """Fill free seats from the waitlist (first come, first served)."""
    course = one("SELECT * FROM courses WHERE id = ?", (course_id,))
    if not course or course["status"] != "Active":
        return 0
    promoted = 0
    while not course["capacity"] or seats_taken(course_id) < course["capacity"]:
        nxt = one("SELECT * FROM waitlist WHERE course_id = ? ORDER BY created_at, id LIMIT 1", (course_id,))
        if not nxt:
            break
        eid = create_enrollment(nxt["student_id"], course_id, quiet=True)
        db().execute("DELETE FROM waitlist WHERE id = ?", (nxt["id"],))
        if eid:
            promoted += 1
            notify_student(nxt["student_id"], "A seat opened up!",
                           f"You've been enrolled in “{course['title']}” from the waitlist.",
                           f"/portal/course/{course_id}")
        if not course["capacity"]:
            continue
    db().commit()
    return promoted


def finalize_completion(enrollment_id):
    """Ensure completed enrollments have a completion date and certificate code."""
    e = one("SELECT * FROM enrollments WHERE id = ?", (enrollment_id,))
    if e and e["status"] == "Completed":
        first_time = not e["certificate_code"]
        db().execute("UPDATE enrollments SET completed_at = COALESCE(completed_at, CURRENT_TIMESTAMP), "
                     "certificate_code = COALESCE(certificate_code, ?), progress = 100 WHERE id = ?",
                     (new_certificate_code(), enrollment_id))
        if first_time:
            c = one("SELECT title FROM courses WHERE id = ?", (e["course_id"],))
            notify_student(e["student_id"], "🎉 Certificate earned",
                           f"Congratulations on completing “{c['title']}”! Your certificate is ready.",
                           f"/certificate/{enrollment_id}")


def course_items(course_id):
    lessons = scalar("SELECT COUNT(*) FROM lessons l JOIN modules m ON m.id = l.module_id WHERE m.course_id = ?",
                     (course_id,))
    quizzes = scalar("SELECT COUNT(*) FROM quizzes q WHERE q.course_id = ? AND "
                     "EXISTS (SELECT 1 FROM quiz_questions qq WHERE qq.quiz_id = q.id)", (course_id,))
    return lessons, quizzes


def recalc_progress(enrollment_id):
    """Progress = completed lessons + passed quizzes, over all lessons + quizzes in the course."""
    e = one("SELECT * FROM enrollments WHERE id = ?", (enrollment_id,))
    if not e:
        return
    lessons, quizzes = course_items(e["course_id"])
    total = lessons + quizzes
    if not total:
        return
    done = scalar("SELECT COUNT(*) FROM lesson_progress lp JOIN lessons l ON l.id = lp.lesson_id "
                  "JOIN modules m ON m.id = l.module_id WHERE lp.enrollment_id = ? AND m.course_id = ?",
                  (enrollment_id, e["course_id"]))
    done += scalar("SELECT COUNT(DISTINCT quiz_id) FROM quiz_attempts WHERE enrollment_id = ? AND passed = 1",
                   (enrollment_id,))
    progress = min(100, round(done * 100 / total))
    status = e["status"]
    if status != "Dropped":
        status = "Completed" if progress >= 100 else "Active"
    db().execute("UPDATE enrollments SET progress = ?, status = ? WHERE id = ?", (progress, status, enrollment_id))
    if status == "Completed" and e["status"] != "Completed":
        finalize_completion(enrollment_id)
        log("completed course", f"enrollment #{enrollment_id}")


def letter_grade(pct):
    if pct is None:
        return None
    for cutoff, letter in ((90, "A+"), (80, "A"), (70, "B"), (60, "C"), (50, "D")):
        if pct >= cutoff:
            return letter
    return "F"


def recalc_grade(enrollment_id):
    """Score = average of best quiz percentages and graded assignment percentages."""
    e = one("SELECT * FROM enrollments WHERE id = ?", (enrollment_id,))
    if not e:
        return
    parts = [r[0] for r in rows("SELECT MAX(percent) FROM quiz_attempts WHERE enrollment_id = ? GROUP BY quiz_id",
                                (enrollment_id,))]
    parts += [r[0] for r in rows("""SELECT s.score * 100.0 / NULLIF(a.max_points, 0) FROM submissions s
                                    JOIN assignments a ON a.id = s.assignment_id
                                    WHERE s.enrollment_id = ? AND s.score IS NOT NULL""", (enrollment_id,))
              if r[0] is not None]
    score = round(sum(parts) / len(parts), 1) if parts else None
    if e["grade_manual"]:
        db().execute("UPDATE enrollments SET score = ? WHERE id = ?", (score, enrollment_id))
    else:
        db().execute("UPDATE enrollments SET score = ?, grade = ? WHERE id = ?",
                     (score, letter_grade(score), enrollment_id))


def course_outline(course_id, enrollment=None):
    """Modules with lessons; with an enrollment, adds done / locked (drip) / unlock date flags."""
    mods = rows("SELECT * FROM modules WHERE course_id = ? ORDER BY position, id", (course_id,))
    done, start = set(), None
    if enrollment:
        done = {r[0] for r in rows("SELECT lesson_id FROM lesson_progress WHERE enrollment_id = ?",
                                   (enrollment["id"],))}
        try:
            start = datetime.fromisoformat(str(enrollment["enrollment_date"]))
        except (TypeError, ValueError):
            start = utcnow()
    files = {}
    for f in rows("""SELECT f.* FROM lesson_files f JOIN lessons l ON l.id = f.lesson_id
                     JOIN modules m ON m.id = l.module_id WHERE m.course_id = ?""", (course_id,)):
        files.setdefault(f["lesson_id"], []).append(dict(f))
    outline = []
    for m in mods:
        lessons = []
        for l in rows("SELECT * FROM lessons WHERE module_id = ? ORDER BY position, id", (m["id"],)):
            item = dict(l, done=l["id"] in done, locked=False, unlock_on=None, files=files.get(l["id"], []))
            days = l["unlock_after_days"] or 0
            if start and days > 0:
                unlock = start + timedelta(days=days)
                if unlock > utcnow() and not item["done"]:
                    item["locked"], item["unlock_on"] = True, unlock
            lessons.append(item)
        outline.append({"module": m, "lessons": lessons, "minutes": sum(l["duration_min"] or 0 for l in lessons)})
    return outline


def course_rating(course_id):
    r = one("SELECT ROUND(AVG(rating), 1) AS avg, COUNT(*) AS n FROM reviews WHERE course_id = ?", (course_id,))
    return (r["avg"] or 0, r["n"])


# SQL fragment: courses with seat/rating/lesson aggregates
COURSE_STATS_SQL = """
    SELECT c.*,
        (SELECT COUNT(*) FROM enrollments e WHERE e.course_id = c.id AND e.status != 'Dropped') AS enrolled,
        (SELECT ROUND(AVG(rating), 1) FROM reviews r WHERE r.course_id = c.id) AS rating,
        (SELECT COUNT(*) FROM reviews r WHERE r.course_id = c.id) AS reviews_count,
        (SELECT COUNT(*) FROM lessons l JOIN modules m ON m.id = l.module_id WHERE m.course_id = c.id) AS lessons_count
    FROM courses c
"""


# ------------------------------------------------------------------ template helpers

def register_template_helpers(app):
    from .markdown import render as render_markdown

    # Globals (unlike context-processor values) are also visible inside imported macros.
    app.jinja_env.globals.update(csrf_token=csrf_token, url_with=url_with)

    @app.template_filter("initials")
    def initials(name):
        parts = (name or "?").split()
        return "".join(p[0] for p in parts[:2]).upper()

    @app.template_filter("datefmt")
    def datefmt(value, fmt="%d %b %Y"):
        if not value:
            return "—"
        if isinstance(value, datetime):
            return value.strftime(fmt)
        try:
            return datetime.fromisoformat(str(value)).strftime(fmt)
        except ValueError:
            return value

    @app.template_filter("timeago")
    def timeago(value):
        if not value:
            return ""
        try:
            dt = value if isinstance(value, datetime) else datetime.fromisoformat(str(value))
        except ValueError:
            return value
        secs = (utcnow() - dt).total_seconds()
        if secs < 0:
            secs = -secs
            for unit, size in (("day", 86400), ("hour", 3600), ("minute", 60)):
                if secs >= size:
                    n = int(secs // size)
                    return f"in {n} {unit}{'s' if n != 1 else ''}"
            return "soon"
        for unit, size in (("year", 31536000), ("month", 2592000), ("day", 86400), ("hour", 3600), ("minute", 60)):
            if secs >= size:
                n = int(secs // size)
                return f"{n} {unit}{'s' if n != 1 else ''} ago"
        return "just now"

    @app.template_filter("hue")
    def hue(text):
        return sum(ord(c) for c in (text or "")) * 37 % 360

    @app.template_filter("money")
    def money(value):
        value = value or 0
        if value == 0:
            return "Free"
        symbol = setting("currency", "₹")
        return f"{symbol}{value:,.0f}" if float(value).is_integer() else f"{symbol}{value:,.2f}"

    @app.template_filter("amount")
    def amount(value):
        value = value or 0
        symbol = setting("currency", "₹")
        return f"{symbol}{value:,.0f}" if float(value).is_integer() else f"{symbol}{value:,.2f}"

    @app.template_filter("minutes")
    def minutes(value):
        h, m = divmod(int(value or 0), 60)
        return f"{h}h {m}m" if h else f"{m}m"

    @app.template_filter("filesize")
    def filesize(n):
        n = n or 0
        for unit in ("B", "KB", "MB"):
            if n < 1024:
                return f"{n:.0f} {unit}"
            n /= 1024
        return f"{n:.1f} GB"

    @app.template_filter("nl2br")
    def nl2br(text):
        return Markup("<br>".join(escape(text or "").split("\n")))

    @app.template_filter("markdown")
    def markdown(text):
        return render_markdown(text)

    @app.template_filter("embed_url")
    def embed_url(url):
        """Turn YouTube/Vimeo links into embeddable URLs; return None otherwise."""
        if not url:
            return None
        u = urlparse(url)
        host = u.netloc.lower().replace("www.", "")
        if host in ("youtube.com", "m.youtube.com") and u.path == "/watch":
            vid = parse_qs(u.query).get("v", [None])[0]
            return f"https://www.youtube.com/embed/{vid}" if vid else None
        if host == "youtu.be":
            return f"https://www.youtube.com/embed/{u.path.lstrip('/')}"
        if host == "youtube.com" and u.path.startswith("/embed/"):
            return url
        m = re.match(r"^/(\d+)", u.path)
        if host == "vimeo.com" and m:
            return f"https://player.vimeo.com/video/{m.group(1)}"
        return None

    @app.context_processor
    def inject():
        user = current_user()
        unread, recent = 0, []
        if user:
            unread = scalar("SELECT COUNT(*) FROM notifications WHERE user_id = ? AND read_at IS NULL", (user["id"],))
            recent = rows("SELECT * FROM notifications WHERE user_id = ? ORDER BY id DESC LIMIT 6", (user["id"],))
        theme = THEMES.get(setting("theme", "sapphire"), THEMES["sapphire"])
        return {
            "now": datetime.now(),
            "current_user": user,
            "is_staff": is_staff(),
            "is_admin": is_admin(),
            "site": settings(),
            "theme": theme,
            "THEMES": THEMES,
            "unread_count": unread,
            "recent_notifications": recent,
            "CATEGORIES": CATEGORIES,
            "LEVELS": LEVELS,
            "COURSE_STATUSES": COURSE_STATUSES,
            "ENROLLMENT_STATUSES": ENROLLMENT_STATUSES,
            "PAYMENT_STATUSES": PAYMENT_STATUSES,
            "ATTENDANCE_STATUSES": ATTENDANCE_STATUSES,
            "ROLES": ROLES,
        }
