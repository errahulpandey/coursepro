"""Public website: landing page, course catalog, course pages, certificates."""
from flask import Blueprint, abort, redirect, render_template, request, url_for

from .utils import (CATEGORIES, COURSE_STATS_SQL, LEVELS, course_outline, course_rating,
                    current_user, get_or_404, has_completed, is_staff, one, paginate, rows, scalar)

bp = Blueprint("public", __name__)


def _student_enrollment(course_id):
    user = current_user()
    if user and user["role"] == "student" and user["student_id"]:
        return one("SELECT * FROM enrollments WHERE student_id = ? AND course_id = ?",
                   (user["student_id"], course_id))
    return None


@bp.route("/")
def landing():
    stats = {
        "courses": scalar("SELECT COUNT(*) FROM courses WHERE status = 'Active'"),
        "students": scalar("SELECT COUNT(*) FROM students"),
        "lessons": scalar("SELECT COUNT(*) FROM lessons"),
        "certificates": scalar("SELECT COUNT(*) FROM enrollments WHERE certificate_code IS NOT NULL"),
        "rating": scalar("SELECT ROUND(AVG(rating), 1) FROM reviews") or 0,
    }
    featured = rows(f"""
        SELECT * FROM ({COURSE_STATS_SQL}) WHERE status = 'Active'
        ORDER BY featured DESC, enrolled DESC, id DESC LIMIT 6
    """)
    categories = rows("""
        SELECT category, COUNT(*) AS n FROM courses WHERE status = 'Active'
        GROUP BY category ORDER BY n DESC LIMIT 8
    """)
    testimonials = rows("""
        SELECT r.*, s.name, c.title FROM reviews r
        JOIN students s ON s.id = r.student_id JOIN courses c ON c.id = r.course_id
        WHERE r.rating >= 4 AND COALESCE(r.comment, '') != ''
        ORDER BY r.created_at DESC LIMIT 3
    """)
    return render_template("public/landing.html", stats=stats, featured=featured,
                           categories=categories, testimonials=testimonials)


@bp.route("/catalog")
def catalog():
    q = request.args.get("q", "").strip()
    category = request.args.get("category", "")
    level = request.args.get("level", "")
    price = request.args.get("price", "")
    sort = request.args.get("sort", "popular")

    sql = f"SELECT * FROM ({COURSE_STATS_SQL}) WHERE status = 'Active'"
    args = []
    if q:
        # also match lesson titles/content so learners can search inside course material
        sql += """ AND (title LIKE ? OR instructor LIKE ? OR description LIKE ? OR id IN (
                     SELECT m.course_id FROM lessons l JOIN modules m ON m.id = l.module_id
                     WHERE l.title LIKE ? OR l.content LIKE ?))"""
        args += [f"%{q}%"] * 5
    if category in CATEGORIES:
        sql += " AND category = ?"
        args.append(category)
    if level in LEVELS:
        sql += " AND level = ?"
        args.append(level)
    if price == "free":
        sql += " AND COALESCE(price, 0) = 0"
    elif price == "paid":
        sql += " AND price > 0"
    sql += {
        "newest": " ORDER BY id DESC",
        "rating": " ORDER BY COALESCE(rating, 0) DESC, reviews_count DESC",
        "price_low": " ORDER BY price ASC",
        "price_high": " ORDER BY price DESC",
    }.get(sort, " ORDER BY featured DESC, enrolled DESC, id DESC")

    page = paginate(sql, args, per_page=12)
    counts = {r["category"]: r["n"] for r in rows(
        "SELECT category, COUNT(*) AS n FROM courses WHERE status = 'Active' GROUP BY category")}
    return render_template("public/catalog.html", page=page, q=q, category=category,
                           level=level, price=price, sort=sort, counts=counts)


@bp.route("/catalog/<int:id>")
def course(id):
    course = get_or_404(f"SELECT * FROM ({COURSE_STATS_SQL}) WHERE id = ?", (id,))
    if course["status"] != "Active" and not is_staff():
        abort(404)
    outline = course_outline(id)
    avg, count = course_rating(id)
    breakdown = {r["rating"]: r["n"] for r in rows(
        "SELECT rating, COUNT(*) AS n FROM reviews WHERE course_id = ? GROUP BY rating", (id,))}
    reviews = rows("""
        SELECT r.*, s.name FROM reviews r JOIN students s ON s.id = r.student_id
        WHERE r.course_id = ? ORDER BY r.created_at DESC LIMIT 20
    """, (id,))
    related = rows(f"""
        SELECT * FROM ({COURSE_STATS_SQL})
        WHERE status = 'Active' AND category = ? AND id != ? ORDER BY enrolled DESC LIMIT 3
    """, (course["category"], id))
    total_minutes = sum(m["minutes"] for m in outline)
    prerequisite = one("SELECT id, title FROM courses WHERE id = ?", (course["prerequisite_id"],)) \
        if course["prerequisite_id"] else None
    user = current_user()
    student_id = user["student_id"] if user and user["role"] == "student" else None
    meets_prereq = not prerequisite or (student_id and has_completed(student_id, prerequisite["id"]))
    on_waitlist = bool(student_id and one("SELECT 1 FROM waitlist WHERE course_id = ? AND student_id = ?",
                                          (id, student_id)))
    waitlist_count = scalar("SELECT COUNT(*) FROM waitlist WHERE course_id = ?", (id,))
    quizzes = scalar("SELECT COUNT(*) FROM quizzes WHERE course_id = ?", (id,))
    assignments = scalar("SELECT COUNT(*) FROM assignments WHERE course_id = ?", (id,))
    return render_template("public/course.html", course=course, outline=outline, avg=avg,
                           count=count, breakdown=breakdown, reviews=reviews, related=related,
                           enrollment=_student_enrollment(id), total_minutes=total_minutes,
                           prerequisite=prerequisite, meets_prereq=meets_prereq, on_waitlist=on_waitlist,
                           waitlist_count=waitlist_count, quizzes=quizzes, assignments=assignments)


@bp.route("/verify", methods=["GET"])
def verify():
    code = request.args.get("code", "").strip().upper()
    if code:
        return redirect(url_for("public.verify_code", code=code))
    return render_template("public/verify.html", result=None, code="")


@bp.route("/verify/<code>")
def verify_code(code):
    result = one("""
        SELECT e.*, s.name, c.title, c.instructor, c.duration FROM enrollments e
        JOIN students s ON s.id = e.student_id JOIN courses c ON c.id = e.course_id
        WHERE e.certificate_code = ? AND e.status = 'Completed'
    """, (code.upper(),))
    return render_template("public/verify.html", result=result, code=code.upper(), searched=True)


@bp.route("/certificate/<int:enrollment_id>")
def certificate(enrollment_id):
    e = get_or_404("""
        SELECT e.*, s.name, c.title, c.instructor, c.duration, c.level FROM enrollments e
        JOIN students s ON s.id = e.student_id JOIN courses c ON c.id = e.course_id
        WHERE e.id = ?
    """, (enrollment_id,))
    user = current_user()
    owner = user and user["role"] == "student" and user["student_id"] == e["student_id"]
    if not (owner or is_staff()):
        abort(403 if user else 404)
    if e["status"] != "Completed" or not e["certificate_code"]:
        abort(404)
    return render_template("public/certificate.html", e=e)


@bp.route("/receipt/<int:payment_id>")
def receipt(payment_id):
    p = get_or_404("SELECT * FROM payments WHERE id = ?", (payment_id,))
    user = current_user()
    owner = user and user["role"] == "student" and user["student_id"] == p["student_id"]
    if not (owner or is_staff()):
        abort(403 if user else 404)
    student = one("SELECT * FROM students WHERE id = ?", (p["student_id"],))
    return render_template("public/receipt.html", p=p, student=student)
