"""Live sessions, attendance and the calendar."""
import calendar
from datetime import date, datetime

from flask import flash, redirect, render_template, request, url_for

from ..utils import (ATTENDANCE_STATUSES, db, ensure_course_access, form_value, get_or_404, log, notify_student,
                     one, rows, scope_ids, to_int)
from . import bp


def _sessions_url(course_id):
    return url_for("admin.course_detail", id=course_id, tab="sessions")


def _session(sid):
    s = get_or_404("SELECT * FROM live_sessions WHERE id = ?", (sid,))
    ensure_course_access(s["course_id"])
    return s


def _normalise_dt(value):
    """Accept 'YYYY-MM-DDTHH:MM' from <input type=datetime-local> and store 'YYYY-MM-DD HH:MM'."""
    try:
        return datetime.fromisoformat(value.strip()).strftime("%Y-%m-%d %H:%M")
    except (ValueError, AttributeError):
        return None


@bp.route("/courses/<int:id>/sessions", methods=["POST"])
def session_add(id):
    ensure_course_access(id)
    course = get_or_404("SELECT * FROM courses WHERE id = ?", (id,))
    starts = _normalise_dt(request.form.get("starts_at", ""))
    if not form_value("title") or not starts:
        flash("A session needs a title and a valid start time.", "error")
        return redirect(_sessions_url(id))
    db().execute("INSERT INTO live_sessions (course_id, title, starts_at, duration_min, meeting_url, notes) "
                 "VALUES (?, ?, ?, ?, ?, ?)",
                 (id, form_value("title"), starts, to_int(request.form.get("duration_min"), 60, lo=5, hi=600),
                  form_value("meeting_url") or None, form_value("notes")))
    if request.form.get("notify"):
        for e in rows("SELECT student_id FROM enrollments WHERE course_id = ? AND status = 'Active'", (id,)):
            notify_student(e["student_id"], "Live session scheduled",
                           f"“{form_value('title')}” for {course['title']} on {starts}.", f"/portal/course/{id}")
    log("scheduled session", f"{course['title']} · {form_value('title')}")
    db().commit()
    flash("Live session scheduled.", "success")
    return redirect(_sessions_url(id))


@bp.route("/sessions/<int:sid>/edit", methods=["POST"])
def session_edit(sid):
    s = _session(sid)
    starts = _normalise_dt(request.form.get("starts_at", "")) or s["starts_at"]
    db().execute("UPDATE live_sessions SET title = ?, starts_at = ?, duration_min = ?, meeting_url = ?, notes = ? "
                 "WHERE id = ?", (form_value("title") or s["title"], starts,
                                  to_int(request.form.get("duration_min"), 60, lo=5, hi=600),
                                  form_value("meeting_url") or None, form_value("notes"), sid))
    db().commit()
    flash("Session updated.", "success")
    return redirect(url_for("admin.session_attendance", sid=sid))


@bp.route("/sessions/<int:sid>/delete", methods=["POST"])
def session_delete(sid):
    s = _session(sid)
    db().execute("DELETE FROM live_sessions WHERE id = ?", (sid,))
    db().commit()
    flash("Session deleted.", "success")
    return redirect(_sessions_url(s["course_id"]))


@bp.route("/sessions/<int:sid>/attendance", methods=["GET", "POST"])
def session_attendance(sid):
    s = _session(sid)
    course = one("SELECT * FROM courses WHERE id = ?", (s["course_id"],))
    students = rows("""SELECT e.id AS enrollment_id, st.name, st.email, a.status
                       FROM enrollments e JOIN students st ON st.id = e.student_id
                       LEFT JOIN attendance a ON a.enrollment_id = e.id AND a.session_id = ?
                       WHERE e.course_id = ? AND e.status != 'Dropped' ORDER BY st.name""", (sid, s["course_id"]))
    if request.method == "POST":
        for st in students:
            status = request.form.get(f"att_{st['enrollment_id']}")
            if status in ATTENDANCE_STATUSES:
                db().execute("INSERT INTO attendance (session_id, enrollment_id, status) VALUES (?, ?, ?) "
                             "ON CONFLICT(session_id, enrollment_id) DO UPDATE SET status = excluded.status",
                             (sid, st["enrollment_id"], status))
        log("marked attendance", f"{course['title']} · {s['title']}")
        db().commit()
        flash("Attendance saved.", "success")
        return redirect(url_for("admin.session_attendance", sid=sid))
    counts = {k: sum(1 for st in students if st["status"] == k) for k in ATTENDANCE_STATUSES}
    return render_template("admin/session_attendance.html", s=s, course=course, students=students, counts=counts)


# ------------------------------------------------------------------ calendar

def month_grid(year, month, events):
    """Weeks (Mon–Sun) of day dicts with their events."""
    cal = calendar.Calendar(firstweekday=0)
    weeks = []
    for week in cal.monthdatescalendar(year, month):
        weeks.append([{"date": d, "in_month": d.month == month, "today": d == date.today(),
                       "events": events.get(d.isoformat(), [])} for d in week])
    return weeks


def _in(column, ids):
    if ids is None:
        return "", []
    if not ids:
        return " AND 0", []
    return f" AND {column} IN ({','.join('?' * len(ids))})", list(ids)


def calendar_context(ids, link_for):
    """Shared by admin and portal calendars. `ids` = visible course ids, or None for all."""
    today = date.today()
    year = to_int(request.args.get("y"), today.year, lo=2000, hi=2100)
    month = to_int(request.args.get("m"), today.month, lo=1, hi=12)
    prefix = f"{year:04d}-{month:02d}"
    events = {}

    def add(day, item):
        events.setdefault(day[:10], []).append(item)

    frag, args = _in("ls.course_id", ids)
    for s in rows(f"""SELECT ls.*, c.title AS course FROM live_sessions ls JOIN courses c ON c.id = ls.course_id
                      WHERE substr(ls.starts_at, 1, 7) = ? {frag}""", [prefix] + args):
        add(s["starts_at"], {"kind": "session", "title": s["title"], "sub": s["course"], "time": s["starts_at"][11:16],
                             "url": link_for("session", s), "meeting": s["meeting_url"]})
    frag, args = _in("a.course_id", ids)
    for a in rows(f"""SELECT a.*, c.title AS course FROM assignments a JOIN courses c ON c.id = a.course_id
                      WHERE substr(a.due_date, 1, 7) = ? {frag}""", [prefix] + args):
        add(a["due_date"], {"kind": "due", "title": a["title"], "sub": a["course"], "time": "Due",
                            "url": link_for("assignment", a)})
    frag, args = _in("c.id", ids)
    for c in rows(f"""SELECT c.* FROM courses c WHERE (substr(c.start_date, 1, 7) = ? OR substr(c.end_date, 1, 7) = ?)
                      {frag}""", [prefix, prefix] + args):
        if c["start_date"] and c["start_date"].startswith(prefix):
            add(c["start_date"], {"kind": "start", "title": c["title"], "sub": "Course starts", "url": link_for("course", c)})
        if c["end_date"] and c["end_date"].startswith(prefix):
            add(c["end_date"], {"kind": "end", "title": c["title"], "sub": "Course ends", "url": link_for("course", c)})

    prev_m, prev_y = (month - 1, year) if month > 1 else (12, year - 1)
    next_m, next_y = (month + 1, year) if month < 12 else (1, year + 1)
    upcoming = sorted((dict(e, day=d) for d, evs in events.items() for e in evs if d >= today.isoformat()),
                      key=lambda e: (e["day"], e.get("time", "")))[:8]
    return {"weeks": month_grid(year, month, events), "title": date(year, month, 1).strftime("%B %Y"),
            "prev": {"y": prev_y, "m": prev_m}, "next": {"y": next_y, "m": next_m}, "upcoming": upcoming}


@bp.route("/calendar")
def calendar_view():
    # Each kind of row has different columns, so only build the URL for the kind at hand.
    ctx = calendar_context(scope_ids(), lambda kind, r: {
        "session": lambda: url_for("admin.session_attendance", sid=r["id"]),
        "assignment": lambda: url_for("admin.course_detail", id=r["course_id"], tab="assessments"),
        "course": lambda: url_for("admin.course_detail", id=r["id"]),
    }[kind]())
    return render_template("admin/calendar.html", **ctx)
