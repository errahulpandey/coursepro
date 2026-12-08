from datetime import datetime, timedelta

from flask import render_template, request

from ..utils import admin_required, is_admin, rows, scalar, scope_sql, utcnow
from . import bp


@bp.route("/")
def dashboard():
    cf, ca = scope_sql("id")            # courses
    ef, ea = scope_sql("course_id")     # enrollments / reviews / sessions
    own_students = "" if is_admin() else f" AND id IN (SELECT student_id FROM enrollments WHERE 1 = 1 {ef})"
    stats = {
        "courses": scalar(f"SELECT COUNT(*) FROM courses WHERE 1 = 1 {cf}", ca),
        "active_courses": scalar(f"SELECT COUNT(*) FROM courses WHERE status = 'Active' {cf}", ca),
        "students": scalar(f"SELECT COUNT(*) FROM students WHERE 1 = 1 {own_students}", ea),
        "new_students": scalar(f"SELECT COUNT(*) FROM students WHERE created_at >= datetime('now', '-30 days') "
                               f"{own_students}", ea),
        "enrollments": scalar(f"SELECT COUNT(*) FROM enrollments WHERE 1 = 1 {ef}", ea),
        "active_enrollments": scalar(f"SELECT COUNT(*) FROM enrollments WHERE status = 'Active' {ef}", ea),
        "completed": scalar(f"SELECT COUNT(*) FROM enrollments WHERE status = 'Completed' {ef}", ea),
        "avg_progress": round(scalar(f"SELECT COALESCE(AVG(progress), 0) FROM enrollments "
                                     f"WHERE status != 'Dropped' {ef}", ea)),
        "revenue": scalar(f"SELECT COALESCE(SUM(amount), 0) FROM enrollments WHERE payment_status = 'Paid' {ef}", ea),
        "pending_amount": scalar(f"SELECT COALESCE(SUM(amount), 0) FROM enrollments WHERE payment_status = 'Pending' "
                                 f"AND status != 'Dropped' {ef}", ea),
        "pending_count": scalar(f"SELECT COUNT(*) FROM enrollments WHERE payment_status = 'Pending' "
                                f"AND status != 'Dropped' {ef}", ea),
        "rating": scalar(f"SELECT ROUND(AVG(rating), 1) FROM reviews WHERE 1 = 1 {ef}", ea) or 0,
        "reviews": scalar(f"SELECT COUNT(*) FROM reviews WHERE 1 = 1 {ef}", ea),
    }
    stats["completion_rate"] = round(stats["completed"] * 100 / stats["enrollments"]) if stats["enrollments"] else 0
    af, aa = scope_sql("a.course_id")
    mf, ma = scope_sql("m.course_id")
    todo = {
        "grading": scalar(f"SELECT COUNT(*) FROM submissions s JOIN assignments a ON a.id = s.assignment_id "
                          f"WHERE s.score IS NULL {af}", aa),
        "questions": scalar(f"""SELECT COUNT(*) FROM questions q JOIN lessons l ON l.id = q.lesson_id
                                JOIN modules m ON m.id = l.module_id WHERE q.parent_id IS NULL {mf}
                                AND NOT EXISTS (SELECT 1 FROM questions r JOIN users u ON u.id = r.user_id
                                                WHERE r.parent_id = q.id AND u.role IN ('admin', 'instructor'))""", ma),
        "waitlist": scalar(f"SELECT COUNT(*) FROM waitlist WHERE 1 = 1 {ef}", ea),
        "pending_payments": scalar("SELECT COUNT(*) FROM payments WHERE status = 'pending'") if is_admin() else 0,
    }

    counts = {r["d"]: r["n"] for r in rows(
        f"SELECT date(enrollment_date) AS d, COUNT(*) AS n FROM enrollments "
        f"WHERE enrollment_date >= date('now', '-13 days') {ef} GROUP BY d", ea)}
    today = utcnow().date()
    trend = [{"label": (today - timedelta(days=i)).strftime("%d %b"),
              "count": counts.get((today - timedelta(days=i)).isoformat(), 0)}
             for i in range(13, -1, -1)]

    top_courses = rows(f"""
        SELECT c.id, c.title, c.capacity, COUNT(e.id) AS enrolled
        FROM courses c LEFT JOIN enrollments e ON e.course_id = c.id AND e.status != 'Dropped'
        WHERE 1 = 1 {cf.replace('id IN', 'c.id IN')}
        GROUP BY c.id ORDER BY enrolled DESC, c.title LIMIT 5
    """, ca)
    rf, ra = scope_sql("e.course_id")
    recent = rows(f"""
        SELECT e.id, e.enrollment_date, e.status, e.payment_status, s.id AS student_id, s.name,
               c.id AS course_id, c.title
        FROM enrollments e JOIN students s ON s.id = e.student_id JOIN courses c ON c.id = e.course_id
        WHERE 1 = 1 {rf} ORDER BY e.enrollment_date DESC, e.id DESC LIMIT 6
    """, ra)
    activity = rows("SELECT * FROM activity_log ORDER BY id DESC LIMIT 8") if is_admin() else []
    upcoming = rows(f"""
        SELECT id, title, start_date, category FROM courses
        WHERE start_date >= date('now') AND status = 'Active' {cf} ORDER BY start_date LIMIT 4
    """, ca)
    sf, sa = scope_sql("ls.course_id")
    sessions = rows(f"""
        SELECT ls.*, c.title AS course FROM live_sessions ls JOIN courses c ON c.id = ls.course_id
        WHERE ls.starts_at >= datetime('now', '-1 hour', 'localtime') {sf} ORDER BY ls.starts_at LIMIT 5
    """, sa)
    return render_template("admin/dashboard.html", stats=stats, trend=trend, todo=todo, sessions=sessions,
                           trend_max=max([t["count"] for t in trend] + [1]),
                           top_courses=top_courses, recent=recent, activity=activity, upcoming=upcoming)


@bp.route("/reports")
@admin_required
def reports():
    months = max(3, min(24, int(request.args.get("months", 6) or 6)))
    today = utcnow().date().replace(day=1)
    labels = []
    y, m = today.year, today.month
    for _ in range(months):
        labels.append(f"{y:04d}-{m:02d}")
        m -= 1
        if m == 0:
            y, m = y - 1, 12
    labels.reverse()

    rev = {r["ym"]: r for r in rows("""
        SELECT strftime('%Y-%m', enrollment_date) AS ym,
               SUM(CASE WHEN payment_status = 'Paid' THEN amount ELSE 0 END) AS revenue,
               COUNT(*) AS enrollments
        FROM enrollments WHERE strftime('%Y-%m', enrollment_date) >= ? GROUP BY ym
    """, (labels[0],))}
    monthly = [{"label": datetime.strptime(l, "%Y-%m").strftime("%b %y"),
                "revenue": (rev[l]["revenue"] if l in rev else 0) or 0,
                "enrollments": rev[l]["enrollments"] if l in rev else 0} for l in labels]

    by_course = rows("""
        SELECT c.id, c.title, c.category,
            COUNT(e.id) AS enrollments,
            SUM(CASE WHEN e.status = 'Completed' THEN 1 ELSE 0 END) AS completed,
            SUM(CASE WHEN e.status = 'Dropped' THEN 1 ELSE 0 END) AS dropped,
            COALESCE(SUM(CASE WHEN e.payment_status = 'Paid' THEN e.amount END), 0) AS revenue,
            COALESCE(ROUND(AVG(CASE WHEN e.status != 'Dropped' THEN e.progress END)), 0) AS avg_progress,
            (SELECT ROUND(AVG(rating), 1) FROM reviews r WHERE r.course_id = c.id) AS rating
        FROM courses c LEFT JOIN enrollments e ON e.course_id = c.id
        GROUP BY c.id ORDER BY revenue DESC, enrollments DESC
    """)
    status_split = {r["status"]: r["n"] for r in rows(
        "SELECT status, COUNT(*) AS n FROM enrollments GROUP BY status")}
    payment_split = rows("""
        SELECT payment_status AS status, COUNT(*) AS n, COALESCE(SUM(amount), 0) AS total
        FROM enrollments GROUP BY payment_status
    """)
    top_students = rows("""
        SELECT s.id, s.name, s.email, COUNT(e.id) AS courses,
               SUM(CASE WHEN e.status = 'Completed' THEN 1 ELSE 0 END) AS completed,
               COALESCE(ROUND(AVG(e.progress)), 0) AS avg_progress
        FROM students s JOIN enrollments e ON e.student_id = s.id AND e.status != 'Dropped'
        GROUP BY s.id ORDER BY completed DESC, avg_progress DESC LIMIT 8
    """)
    by_category = rows("""
        SELECT c.category, COUNT(e.id) AS n FROM courses c
        LEFT JOIN enrollments e ON e.course_id = c.id GROUP BY c.category ORDER BY n DESC
    """)
    return render_template("admin/reports.html", monthly=monthly, months=months,
                           rev_max=max([m["revenue"] for m in monthly] + [1]),
                           enr_max=max([m["enrollments"] for m in monthly] + [1]),
                           by_course=by_course, status_split=status_split,
                           payment_split=payment_split, top_students=top_students,
                           by_category=by_category,
                           cat_max=max([c["n"] for c in by_category] + [1]))
