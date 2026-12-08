from flask import flash, redirect, render_template, request, url_for

from ..trash import move_to_trash
from ..uploads import delete_upload, save_upload
from ..utils import (CATEGORIES, COURSE_STATS_SQL, COURSE_STATUSES, LEVELS, admin_required, back, choice,
                     course_outline, course_rating, current_user, db, ensure_course_access, form_value, get_or_404,
                     is_admin, log, one, paginate, promote_waitlist, recalc_progress, rows, scalar, scope_sql,
                     to_float, to_int)
from . import bp


def _course_form(existing=None):
    if is_admin():
        instructor_id = to_int(request.form.get("instructor_id"), 0) or None
    else:  # instructors always own the courses they create/edit
        instructor_id = current_user()["id"]
    prereq = to_int(request.form.get("prerequisite_id"), 0) or None
    if existing and prereq == existing["id"]:
        prereq = None
    return (
        form_value("title"), form_value("instructor"), form_value("duration"), form_value("description"),
        choice(form_value("category"), CATEGORIES, "General"), choice(form_value("level"), LEVELS, "Beginner"),
        to_int(request.form.get("capacity"), 30, lo=1, hi=100000), to_float(request.form.get("price")),
        choice(form_value("status"), COURSE_STATUSES, "Active"),
        form_value("start_date") or None, form_value("end_date") or None, instructor_id,
        1 if request.form.get("featured") else 0, form_value("outcomes"), prereq,
    )


def _save_cover(course_id, old=None):
    try:
        saved = save_upload(request.files.get("cover"), "covers")
    except ValueError as exc:
        flash(str(exc), "error")
        return
    if saved:
        delete_upload("covers", old)
        db().execute("UPDATE courses SET cover_path = ? WHERE id = ?", (saved[0], course_id))
    elif request.form.get("remove_cover") and old:
        delete_upload("covers", old)
        db().execute("UPDATE courses SET cover_path = NULL WHERE id = ?", (course_id,))


def _form_context(course=None):
    return {
        "instructors": rows("SELECT id, username, full_name FROM users WHERE role IN ('admin', 'instructor') "
                            "AND is_active = 1 ORDER BY COALESCE(full_name, username)"),
        "all_courses": rows("SELECT id, title FROM courses WHERE id != ? ORDER BY title",
                            (course["id"] if course else 0,)),
    }


@bp.route("/courses")
def courses():
    q = request.args.get("q", "").strip()
    category, level, status = request.args.get("category", ""), request.args.get("level", ""), request.args.get("status", "")
    sort, view = request.args.get("sort", "newest"), request.args.get("view", "grid")

    frag, args = scope_sql("id")
    sql = f"SELECT * FROM ({COURSE_STATS_SQL}) WHERE 1 = 1 {frag}"
    if q:
        sql += " AND (title LIKE ? OR instructor LIKE ? OR description LIKE ?)"
        args += [f"%{q}%"] * 3
    for col, val, options in (("category", category, CATEGORIES), ("level", level, LEVELS),
                              ("status", status, COURSE_STATUSES)):
        if val in options:
            sql += f" AND {col} = ?"
            args.append(val)
    sql += {"title": " ORDER BY title COLLATE NOCASE", "popular": " ORDER BY enrolled DESC, title",
            "price": " ORDER BY price", "rating": " ORDER BY COALESCE(rating, 0) DESC"}.get(sort, " ORDER BY id DESC")
    page = paginate(sql, args, per_page=12)
    return render_template("admin/courses.html", page=page, q=q, category=category, level=level,
                           status=status, sort=sort, view=view)


@bp.route("/courses/new", methods=["GET", "POST"])
def course_new():
    if request.method == "POST":
        data = _course_form()
        cid = db().execute("""
            INSERT INTO courses (title, instructor, duration, description, category, level, capacity, price, status,
                                 start_date, end_date, instructor_id, featured, outcomes, prerequisite_id, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)""", data).lastrowid
        _save_cover(cid)
        log("created course", data[0])
        db().commit()
        flash("Course created! Now add modules, lessons and assessments.", "success")
        return redirect(url_for("admin.course_detail", id=cid, tab="curriculum"))
    return render_template("admin/course_form.html", course=None, **_form_context())


@bp.route("/courses/<int:id>/edit", methods=["GET", "POST"])
def course_edit(id):
    ensure_course_access(id)
    course = get_or_404("SELECT * FROM courses WHERE id = ?", (id,))
    if request.method == "POST":
        data = _course_form(course)
        db().execute("""
            UPDATE courses SET title = ?, instructor = ?, duration = ?, description = ?, category = ?, level = ?,
                   capacity = ?, price = ?, status = ?, start_date = ?, end_date = ?, instructor_id = ?,
                   featured = ?, outcomes = ?, prerequisite_id = ?
            WHERE id = ?""", data + (id,))
        _save_cover(id, course["cover_path"])
        log("updated course", data[0])
        db().commit()
        promote_waitlist(id)  # capacity may have grown
        flash("Course updated.", "success")
        return redirect(url_for("admin.course_detail", id=id))
    return render_template("admin/course_form.html", course=course, **_form_context(course))


@bp.route("/courses/<int:id>")
def course_detail(id):
    ensure_course_access(id)
    course = get_or_404(f"SELECT * FROM ({COURSE_STATS_SQL}) WHERE id = ?", (id,))
    tab = request.args.get("tab", "overview")
    enrolled = rows("""
        SELECT e.*, s.name, s.email,
            (SELECT COUNT(*) FROM attendance a JOIN live_sessions ls ON ls.id = a.session_id
              WHERE a.enrollment_id = e.id AND a.status IN ('Present', 'Late')) AS attended
        FROM enrollments e JOIN students s ON s.id = e.student_id
        WHERE e.course_id = ? ORDER BY e.enrollment_date DESC""", (id,))
    available = rows("""SELECT id, name FROM students WHERE id NOT IN
                        (SELECT student_id FROM enrollments WHERE course_id = ? AND status != 'Dropped')
                        ORDER BY name""", (id,))
    outline = course_outline(id)
    active = [e for e in enrolled if e["status"] != "Dropped"]
    avg, count = course_rating(id)
    stats = {
        "active": len(active),
        "avg_progress": round(sum(e["progress"] or 0 for e in active) / len(active)) if active else 0,
        "completed": sum(1 for e in enrolled if e["status"] == "Completed"),
        "revenue": sum(e["amount"] or 0 for e in enrolled if e["payment_status"] == "Paid"),
        "rating": avg, "reviews": count,
    }

    # lesson drop-off funnel: share of active students who completed each lesson
    funnel = []
    if active:
        done_counts = {r["lesson_id"]: r["n"] for r in rows("""
            SELECT lp.lesson_id, COUNT(*) AS n FROM lesson_progress lp
            JOIN enrollments e ON e.id = lp.enrollment_id
            WHERE e.course_id = ? AND e.status != 'Dropped' GROUP BY lp.lesson_id""", (id,))}
        for m in outline:
            for l in m["lessons"]:
                n = done_counts.get(l["id"], 0)
                funnel.append({"title": l["title"], "n": n, "pct": round(n * 100 / len(active))})

    ctx = dict(course=course, tab=tab, enrolled=enrolled, available=available, outline=outline, stats=stats,
               funnel=funnel, total_sessions=scalar("SELECT COUNT(*) FROM live_sessions WHERE course_id = ? "
                                                    "AND starts_at <= datetime('now')", (id,)))
    ctx["reviews"] = rows("SELECT r.*, s.name FROM reviews r JOIN students s ON s.id = r.student_id "
                          "WHERE r.course_id = ? ORDER BY r.created_at DESC", (id,))
    ctx["announcements"] = rows("SELECT * FROM announcements WHERE course_id = ? ORDER BY pinned DESC, created_at DESC", (id,))
    ctx["waitlist"] = rows("SELECT w.*, s.name, s.email FROM waitlist w JOIN students s ON s.id = w.student_id "
                           "WHERE w.course_id = ? ORDER BY w.created_at", (id,))
    ctx["quizzes"] = rows("""SELECT q.*, (SELECT COUNT(*) FROM quiz_questions WHERE quiz_id = q.id) AS questions,
                                (SELECT COUNT(DISTINCT enrollment_id) FROM quiz_attempts WHERE quiz_id = q.id) AS takers,
                                (SELECT ROUND(AVG(percent)) FROM quiz_attempts WHERE quiz_id = q.id) AS avg_pct
                             FROM quizzes q WHERE q.course_id = ? ORDER BY q.position, q.id""", (id,))
    ctx["assignments"] = rows("""SELECT a.*, (SELECT COUNT(*) FROM submissions WHERE assignment_id = a.id) AS submitted,
                                    (SELECT COUNT(*) FROM submissions WHERE assignment_id = a.id AND score IS NULL) AS ungraded
                                 FROM assignments a WHERE a.course_id = ? ORDER BY COALESCE(a.due_date, '9999'), a.id""", (id,))
    ctx["sessions"] = rows("""SELECT ls.*, (SELECT COUNT(*) FROM attendance a WHERE a.session_id = ls.id
                                 AND a.status IN ('Present', 'Late')) AS present
                              FROM live_sessions ls WHERE ls.course_id = ? ORDER BY ls.starts_at""", (id,))
    ctx["prerequisite"] = one("SELECT id, title FROM courses WHERE id = ?", (course["prerequisite_id"],)) \
        if course["prerequisite_id"] else None
    return render_template("admin/course_detail.html", **ctx)


@bp.route("/courses/<int:id>/delete", methods=["POST"])
@admin_required
def course_delete(id):
    course = get_or_404("SELECT * FROM courses WHERE id = ?", (id,))
    move_to_trash("course", "courses", id, course["title"], current_user()["id"])
    db().execute("DELETE FROM enrollments WHERE course_id = ?", (id,))
    db().execute("DELETE FROM courses WHERE id = ?", (id,))
    log("deleted course", course["title"])
    db().commit()
    flash(f"Course “{course['title']}” moved to the trash. You can restore it from Admin → Trash.", "success")
    return redirect(url_for("admin.courses"))


@bp.route("/courses/<int:id>/duplicate", methods=["POST"])
def course_duplicate(id):
    ensure_course_access(id)
    c = get_or_404("SELECT * FROM courses WHERE id = ?", (id,))
    conn = db()
    new_id = conn.execute("""
        INSERT INTO courses (title, instructor, duration, description, category, level, capacity, price, status,
                             start_date, end_date, instructor_id, featured, outcomes, prerequisite_id, cover_path, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'Draft', ?, ?, ?, 0, ?, ?, NULL, CURRENT_TIMESTAMP)
    """, (c["title"] + " (copy)", c["instructor"], c["duration"], c["description"], c["category"], c["level"],
          c["capacity"], c["price"], c["start_date"], c["end_date"], c["instructor_id"], c["outcomes"],
          c["prerequisite_id"])).lastrowid
    for m in rows("SELECT * FROM modules WHERE course_id = ? ORDER BY position, id", (id,)):
        mid = conn.execute("INSERT INTO modules (course_id, title, position) VALUES (?, ?, ?)",
                           (new_id, m["title"], m["position"])).lastrowid
        conn.execute("""INSERT INTO lessons (module_id, title, content, video_url, duration_min, is_preview, position,
                                             unlock_after_days)
                        SELECT ?, title, content, video_url, duration_min, is_preview, position, unlock_after_days
                        FROM lessons WHERE module_id = ?""", (mid, m["id"]))
    for q in rows("SELECT * FROM quizzes WHERE course_id = ?", (id,)):
        qid = conn.execute("INSERT INTO quizzes (course_id, title, description, pass_mark, max_attempts, position) "
                           "VALUES (?, ?, ?, ?, ?, ?)", (new_id, q["title"], q["description"], q["pass_mark"],
                                                         q["max_attempts"], q["position"])).lastrowid
        conn.execute("INSERT INTO quiz_questions (quiz_id, text, options, correct, points, position) "
                     "SELECT ?, text, options, correct, points, position FROM quiz_questions WHERE quiz_id = ?",
                     (qid, q["id"]))
    conn.execute("INSERT INTO assignments (course_id, title, instructions, due_date, max_points, allow_file) "
                 "SELECT ?, title, instructions, due_date, max_points, allow_file FROM assignments WHERE course_id = ?",
                 (new_id, id))
    log("duplicated course", c["title"])
    conn.commit()
    flash("Course duplicated as a draft (curriculum, quizzes and assignments included).", "success")
    return redirect(url_for("admin.course_detail", id=new_id))


@bp.route("/courses/<int:id>/feature", methods=["POST"])
def course_feature(id):
    ensure_course_access(id)
    db().execute("UPDATE courses SET featured = 1 - COALESCE(featured, 0) WHERE id = ?", (id,))
    db().commit()
    flash("Featured status updated.", "success")
    return back(url_for("admin.course_detail", id=id))


@bp.route("/courses/<int:id>/waitlist/<int:wid>/remove", methods=["POST"])
def waitlist_remove(id, wid):
    ensure_course_access(id)
    db().execute("DELETE FROM waitlist WHERE id = ? AND course_id = ?", (wid, id))
    db().commit()
    flash("Removed from waitlist.", "success")
    return redirect(url_for("admin.course_detail", id=id, tab="students"))


# ------------------------------------------------------------------ curriculum: modules

def _curriculum_url(course_id):
    return url_for("admin.course_detail", id=course_id, tab="curriculum")


def _resync_course_progress(course_id):
    for e in rows("SELECT id FROM enrollments WHERE course_id = ?", (course_id,)):
        recalc_progress(e["id"])


@bp.route("/courses/<int:id>/modules", methods=["POST"])
def module_add(id):
    ensure_course_access(id)
    get_or_404("SELECT id FROM courses WHERE id = ?", (id,))
    title = form_value("title")
    if not title:
        flash("Module title is required.", "error")
    else:
        pos = (scalar("SELECT MAX(position) FROM modules WHERE course_id = ?", (id,)) or 0) + 1
        db().execute("INSERT INTO modules (course_id, title, position) VALUES (?, ?, ?)", (id, title, pos))
        db().commit()
        flash("Module added.", "success")
    return redirect(_curriculum_url(id))


def _module(mid):
    m = get_or_404("SELECT * FROM modules WHERE id = ?", (mid,))
    ensure_course_access(m["course_id"])
    return m


@bp.route("/modules/<int:mid>/rename", methods=["POST"])
def module_rename(mid):
    m = _module(mid)
    if form_value("title"):
        db().execute("UPDATE modules SET title = ? WHERE id = ?", (form_value("title"), mid))
        db().commit()
        flash("Module renamed.", "success")
    return redirect(_curriculum_url(m["course_id"]))


@bp.route("/modules/<int:mid>/delete", methods=["POST"])
def module_delete(mid):
    m = _module(mid)
    purge_lesson_uploads("l.module_id = ?", (mid,))
    db().execute("DELETE FROM modules WHERE id = ?", (mid,))
    _resync_course_progress(m["course_id"])
    db().commit()
    flash("Module and its lessons deleted.", "success")
    return redirect(_curriculum_url(m["course_id"]))


def _move(table, item, scope_col, direction):
    ids = [s["id"] for s in rows(f"SELECT id FROM {table} WHERE {scope_col} = ? ORDER BY position, id", (item[scope_col],))]
    i = ids.index(item["id"])
    j = i - 1 if direction == "up" else i + 1
    if 0 <= j < len(ids):
        ids[i], ids[j] = ids[j], ids[i]
        for pos, sid in enumerate(ids, start=1):
            db().execute(f"UPDATE {table} SET position = ? WHERE id = ?", (pos, sid))
        db().commit()


@bp.route("/modules/<int:mid>/move/<direction>", methods=["POST"])
def module_move(mid, direction):
    m = _module(mid)
    _move("modules", m, "course_id", direction)
    return redirect(_curriculum_url(m["course_id"]))


# ------------------------------------------------------------------ curriculum: lessons

def _lesson_form():
    return (form_value("title"), request.form.get("content", "").strip(), form_value("video_url") or None,
            to_int(request.form.get("duration_min"), 0, lo=0, hi=10000), 1 if request.form.get("is_preview") else 0,
            to_int(request.form.get("unlock_after_days"), 0, lo=0, hi=3650))


def _save_lesson_media(lid, lesson=None):
    """Uploaded lecture video and lecture notes (one of each per lesson)."""
    for kind, field, prefix in (("videos", "video_file", "video"), ("notes", "notes_file", "notes")):
        old = lesson[f"{prefix}_path"] if lesson else None
        try:
            saved = save_upload(request.files.get(field), kind)
        except ValueError as exc:
            flash(str(exc), "error")
            continue
        if saved:
            delete_upload(kind, old)
            db().execute(f"UPDATE lessons SET {prefix}_path = ?, {prefix}_name = ?, {prefix}_size = ? WHERE id = ?",
                         saved + (lid,))
        elif request.form.get(f"remove_{prefix}") and old:
            delete_upload(kind, old)
            db().execute(f"UPDATE lessons SET {prefix}_path = NULL, {prefix}_name = NULL, {prefix}_size = NULL "
                         "WHERE id = ?", (lid,))


def purge_lesson_uploads(where, args):
    """Delete attachment, video and notes files for the lessons matched by `where`."""
    for f in rows(f"SELECT f.file_path FROM lesson_files f JOIN lessons l ON l.id = f.lesson_id WHERE {where}", args):
        delete_upload("lessons", f["file_path"])
    for l in rows(f"SELECT l.video_path, l.notes_path FROM lessons l WHERE {where}", args):
        delete_upload("videos", l["video_path"])
        delete_upload("notes", l["notes_path"])


def _save_lesson_files(lid):
    for f in request.files.getlist("files"):
        if not f or not f.filename:
            continue
        try:
            stored, original, size = save_upload(f, "lessons")
            db().execute("INSERT INTO lesson_files (lesson_id, file_path, file_name, size) VALUES (?, ?, ?, ?)",
                         (lid, stored, original, size))
        except ValueError as exc:
            flash(str(exc), "error")


@bp.route("/modules/<int:mid>/lessons/new", methods=["GET", "POST"])
def lesson_new(mid):
    module = _module(mid)
    course = one("SELECT * FROM courses WHERE id = ?", (module["course_id"],))
    if request.method == "POST":
        pos = (scalar("SELECT MAX(position) FROM lessons WHERE module_id = ?", (mid,)) or 0) + 1
        lid = db().execute("INSERT INTO lessons (module_id, title, content, video_url, duration_min, is_preview, "
                           "unlock_after_days, position) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                           (mid,) + _lesson_form() + (pos,)).lastrowid
        _save_lesson_files(lid)
        _save_lesson_media(lid)
        _resync_course_progress(course["id"])
        log("added lesson", f"{course['title']} · {form_value('title')}")
        db().commit()
        flash("Lesson added.", "success")
        if request.form.get("add_another"):
            return redirect(url_for("admin.lesson_new", mid=mid))
        return redirect(_curriculum_url(course["id"]))
    return render_template("admin/lesson_form.html", lesson=None, module=module, course=course, files=[])


def _lesson(lid):
    lesson = get_or_404("SELECT l.*, m.course_id FROM lessons l JOIN modules m ON m.id = l.module_id WHERE l.id = ?", (lid,))
    ensure_course_access(lesson["course_id"])
    return lesson


@bp.route("/lessons/<int:lid>/edit", methods=["GET", "POST"])
def lesson_edit(lid):
    lesson = _lesson(lid)
    module = one("SELECT * FROM modules WHERE id = ?", (lesson["module_id"],))
    course = one("SELECT * FROM courses WHERE id = ?", (lesson["course_id"],))
    if request.method == "POST":
        db().execute("UPDATE lessons SET title = ?, content = ?, video_url = ?, duration_min = ?, is_preview = ?, "
                     "unlock_after_days = ? WHERE id = ?", _lesson_form() + (lid,))
        _save_lesson_files(lid)
        _save_lesson_media(lid, lesson)
        db().commit()
        flash("Lesson updated.", "success")
        if request.form.get("stay"):
            return redirect(url_for("admin.lesson_edit", lid=lid))
        return redirect(_curriculum_url(course["id"]))
    files = rows("SELECT * FROM lesson_files WHERE lesson_id = ? ORDER BY id", (lid,))
    return render_template("admin/lesson_form.html", lesson=lesson, module=module, course=course, files=files)


@bp.route("/lesson-files/<int:fid>/delete", methods=["POST"])
def lesson_file_delete(fid):
    f = get_or_404("SELECT * FROM lesson_files WHERE id = ?", (fid,))
    _lesson(f["lesson_id"])
    delete_upload("lessons", f["file_path"])
    db().execute("DELETE FROM lesson_files WHERE id = ?", (fid,))
    db().commit()
    flash("Attachment removed.", "success")
    return redirect(url_for("admin.lesson_edit", lid=f["lesson_id"]))


@bp.route("/lessons/<int:lid>/delete", methods=["POST"])
def lesson_delete(lid):
    lesson = _lesson(lid)
    purge_lesson_uploads("l.id = ?", (lid,))
    db().execute("DELETE FROM lessons WHERE id = ?", (lid,))
    _resync_course_progress(lesson["course_id"])
    db().commit()
    flash("Lesson deleted.", "success")
    return redirect(_curriculum_url(lesson["course_id"]))


@bp.route("/lessons/<int:lid>/move/<direction>", methods=["POST"])
def lesson_move(lid, direction):
    lesson = _lesson(lid)
    _move("lessons", lesson, "module_id", direction)
    return redirect(_curriculum_url(lesson["course_id"]))


# ------------------------------------------------------------------ media library

@bp.route("/media-library")
def media_library():
    """All lessons with their uploaded video / notes / attachments, with quick upload."""
    course_id = to_int(request.args.get("course"), 0)
    show = request.args.get("show", "")
    q = request.args.get("q", "").strip()
    frag, args = scope_sql("m.course_id")
    sql = f"""SELECT l.id, l.title, l.video_path, l.video_name, l.video_size, l.video_url, l.notes_path, l.notes_name,
                     l.notes_size, m.title AS module, m.course_id, c.title AS course,
                     (SELECT COUNT(*) FROM lesson_files f WHERE f.lesson_id = l.id) AS attachments
              FROM lessons l JOIN modules m ON m.id = l.module_id JOIN courses c ON c.id = m.course_id
              WHERE 1 = 1 {frag}"""
    if course_id:
        sql += " AND m.course_id = ?"
        args = args + [course_id]
    if q:
        sql += " AND (l.title LIKE ? OR l.video_name LIKE ? OR l.notes_name LIKE ?)"
        args = args + [f"%{q}%"] * 3
    if show == "video":
        sql += " AND l.video_path IS NOT NULL"
    elif show == "notes":
        sql += " AND l.notes_path IS NOT NULL"
    elif show == "missing":
        sql += " AND l.video_path IS NULL AND COALESCE(l.video_url, '') = '' AND l.notes_path IS NULL"
    page = paginate(sql + " ORDER BY c.title, m.position, l.position", args, per_page=20)
    sfrag, sargs = scope_sql("m.course_id")
    totals = one(f"""SELECT COUNT(*) AS lessons, COUNT(l.video_path) AS videos, COUNT(l.notes_path) AS notes,
                            COALESCE(SUM(l.video_size), 0) AS video_bytes, COALESCE(SUM(l.notes_size), 0) AS notes_bytes
                     FROM lessons l JOIN modules m ON m.id = l.module_id WHERE 1 = 1 {sfrag}""", sargs)
    cfrag, cargs = scope_sql("id")
    courses = rows(f"SELECT id, title FROM courses WHERE 1 = 1 {cfrag} ORDER BY title", cargs)
    return render_template("admin/media_library.html", page=page, totals=totals, courses=courses,
                           course_id=course_id, show=show, q=q)


@bp.route("/lessons/<int:lid>/media", methods=["POST"])
def lesson_media_upload(lid):
    lesson = _lesson(lid)
    _save_lesson_media(lid, lesson)
    log("uploaded lesson media", lesson["title"])
    db().commit()
    flash(f"Media updated for “{lesson['title']}”.", "success")
    return back(url_for("admin.media_library"))
