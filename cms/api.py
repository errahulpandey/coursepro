"""Read-only JSON API (v1) with personal access tokens.

Authenticate with:  Authorization: Bearer <token>   (generate one under My account → API access)
"""
import hashlib
from functools import wraps

from flask import Blueprint, g, jsonify, request

from .utils import (COURSE_STATS_SQL, STAFF_ROLES, course_outline, one, rows, scope_sql, to_int)

bp = Blueprint("api", __name__, url_prefix="/api/v1")


def hash_token(token):
    return hashlib.sha256(token.encode()).hexdigest()


def _token_user():
    header = request.headers.get("Authorization", "")
    if not header.startswith("Bearer "):
        return None
    return one("SELECT * FROM users WHERE api_token_hash = ? AND is_active = 1", (hash_token(header[7:].strip()),))


def token_required(*roles):
    def deco(fn):
        @wraps(fn)
        def wrapper(*a, **kw):
            user = _token_user()
            if not user:
                return jsonify(error="unauthorized", message="Missing or invalid API token"), 401
            if roles and user["role"] not in roles:
                return jsonify(error="forbidden"), 403
            g.user = user  # lets scope helpers work for instructors
            return fn(*a, **kw)
        return wrapper
    return deco


def _course_json(c):
    return {"id": c["id"], "title": c["title"], "instructor": c["instructor"], "category": c["category"],
            "level": c["level"], "duration": c["duration"], "price": c["price"], "capacity": c["capacity"],
            "enrolled": c["enrolled"], "rating": c["rating"], "reviews": c["reviews_count"],
            "lessons": c["lessons_count"], "start_date": c["start_date"], "description": c["description"]}


@bp.route("/")
def index():
    return jsonify(name="CoursePro API", version=1, endpoints=[
        "GET /api/v1/courses", "GET /api/v1/courses/<id>", "GET /api/v1/me",
        "GET /api/v1/me/enrollments", "GET /api/v1/students (staff)", "GET /api/v1/enrollments (staff)"])


@bp.route("/courses")
def courses():
    data = rows(f"SELECT * FROM ({COURSE_STATS_SQL}) WHERE status = 'Active' ORDER BY id")
    return jsonify(courses=[_course_json(c) for c in data])


@bp.route("/courses/<int:id>")
def course(id):
    c = one(f"SELECT * FROM ({COURSE_STATS_SQL}) WHERE id = ? AND status = 'Active'", (id,))
    if not c:
        return jsonify(error="not_found"), 404
    data = _course_json(c)
    data["modules"] = [{"title": m["module"]["title"],
                        "lessons": [{"id": l["id"], "title": l["title"], "minutes": l["duration_min"]}
                                    for l in m["lessons"]]} for m in course_outline(id)]
    return jsonify(data)


@bp.route("/me")
@token_required()
def me():
    u = g.user
    return jsonify(id=u["id"], username=u["username"], email=u["email"], full_name=u["full_name"], role=u["role"])


@bp.route("/me/enrollments")
@token_required("student")
def my_enrollments():
    data = rows("""SELECT e.id, e.course_id, c.title, e.status, e.progress, e.grade, e.score, e.payment_status,
                          e.enrollment_date, e.certificate_code
                   FROM enrollments e JOIN courses c ON c.id = e.course_id WHERE e.student_id = ?""",
                (g.user["student_id"],))
    return jsonify(enrollments=[dict(r) for r in data])


@bp.route("/students")
@token_required(*STAFF_ROLES)
def students():
    limit = to_int(request.args.get("limit"), 100, lo=1, hi=500)
    data = rows("SELECT id, name, email, phone, created_at FROM students ORDER BY id LIMIT ?", (limit,))
    return jsonify(students=[dict(r) for r in data])


@bp.route("/enrollments")
@token_required(*STAFF_ROLES)
def enrollments():
    frag, args = scope_sql("e.course_id")
    data = rows(f"""SELECT e.id, e.student_id, s.name AS student, e.course_id, c.title AS course, e.status,
                           e.progress, e.grade, e.payment_status, e.amount, e.enrollment_date
                    FROM enrollments e JOIN students s ON s.id = e.student_id JOIN courses c ON c.id = e.course_id
                    WHERE 1 = 1 {frag} ORDER BY e.id""", args)
    return jsonify(enrollments=[dict(r) for r in data])
