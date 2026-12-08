"""Quizzes (multiple choice, auto-graded), assignments and the grading queue."""
import json

from flask import flash, redirect, render_template, request, url_for

from ..utils import (back, current_user, db, ensure_course_access, form_value, get_or_404, log, notify_student,
                     one, paginate, recalc_grade, recalc_progress, rows, scalar, scope_sql, to_float, to_int)
from . import bp


def _assess_url(course_id):
    return url_for("admin.course_detail", id=course_id, tab="assessments")


def _resync(course_id):
    for e in rows("SELECT id FROM enrollments WHERE course_id = ?", (course_id,)):
        recalc_progress(e["id"])
        recalc_grade(e["id"])


# ------------------------------------------------------------------ quizzes

def _quiz(qid):
    q = get_or_404("SELECT * FROM quizzes WHERE id = ?", (qid,))
    ensure_course_access(q["course_id"])
    return q


@bp.route("/courses/<int:id>/quizzes/new", methods=["POST"])
def quiz_new(id):
    ensure_course_access(id)
    title = form_value("title") or "New quiz"
    pos = (scalar("SELECT MAX(position) FROM quizzes WHERE course_id = ?", (id,)) or 0) + 1
    qid = db().execute("INSERT INTO quizzes (course_id, title, pass_mark, position) VALUES (?, ?, 60, ?)",
                       (id, title, pos)).lastrowid
    log("created quiz", title)
    db().commit()
    flash("Quiz created. Add some questions.", "success")
    return redirect(url_for("admin.quiz_edit", qid=qid))


@bp.route("/quizzes/<int:qid>", methods=["GET", "POST"])
def quiz_edit(qid):
    quiz = _quiz(qid)
    course = one("SELECT * FROM courses WHERE id = ?", (quiz["course_id"],))
    if request.method == "POST":
        db().execute("UPDATE quizzes SET title = ?, description = ?, pass_mark = ?, max_attempts = ? WHERE id = ?",
                     (form_value("title") or quiz["title"], request.form.get("description", "").strip(),
                      to_int(request.form.get("pass_mark"), 60, lo=0, hi=100),
                      to_int(request.form.get("max_attempts"), 0, lo=0, hi=100), qid))
        _resync(course["id"])
        db().commit()
        flash("Quiz settings saved.", "success")
        return redirect(url_for("admin.quiz_edit", qid=qid))
    questions = [dict(q, options=json.loads(q["options"])) for q in
                 rows("SELECT * FROM quiz_questions WHERE quiz_id = ? ORDER BY position, id", (qid,))]
    stats = one("SELECT COUNT(*) AS attempts, COUNT(DISTINCT enrollment_id) AS takers, ROUND(AVG(percent)) AS avg, "
                "SUM(passed) AS passed FROM quiz_attempts WHERE quiz_id = ?", (qid,))
    return render_template("admin/quiz_form.html", quiz=quiz, course=course, questions=questions, stats=stats)


def _question_form():
    options = [o.strip() for o in request.form.getlist("options") if o.strip()]
    correct = to_int(request.form.get("correct"), -1)
    text = form_value("text")
    if not text or len(options) < 2:
        return None, "A question needs text and at least two options."
    # 'correct' indexes the raw option inputs; re-map after removing blanks
    raw = request.form.getlist("options")
    if not (0 <= correct < len(raw)) or not raw[correct].strip():
        return None, "Choose which option is correct."
    correct = options.index(raw[correct].strip())
    return (text, json.dumps(options), correct, to_int(request.form.get("points"), 1, lo=1, hi=100)), None


@bp.route("/quizzes/<int:qid>/questions", methods=["POST"])
def question_add(qid):
    quiz = _quiz(qid)
    data, err = _question_form()
    if err:
        flash(err, "error")
    else:
        pos = (scalar("SELECT MAX(position) FROM quiz_questions WHERE quiz_id = ?", (qid,)) or 0) + 1
        db().execute("INSERT INTO quiz_questions (quiz_id, text, options, correct, points, position) "
                     "VALUES (?, ?, ?, ?, ?, ?)", (qid,) + data + (pos,))
        _resync(quiz["course_id"])
        db().commit()
        flash("Question added.", "success")
    return redirect(url_for("admin.quiz_edit", qid=qid) + "#add-question")


@bp.route("/questions/<int:qq>/edit", methods=["POST"])
def question_edit(qq):
    q = get_or_404("SELECT * FROM quiz_questions WHERE id = ?", (qq,))
    _quiz(q["quiz_id"])
    data, err = _question_form()
    if err:
        flash(err, "error")
    else:
        db().execute("UPDATE quiz_questions SET text = ?, options = ?, correct = ?, points = ? WHERE id = ?", data + (qq,))
        db().commit()
        flash("Question updated.", "success")
    return redirect(url_for("admin.quiz_edit", qid=q["quiz_id"]))


@bp.route("/questions/<int:qq>/delete", methods=["POST"])
def question_delete(qq):
    q = get_or_404("SELECT * FROM quiz_questions WHERE id = ?", (qq,))
    quiz = _quiz(q["quiz_id"])
    db().execute("DELETE FROM quiz_questions WHERE id = ?", (qq,))
    _resync(quiz["course_id"])
    db().commit()
    flash("Question deleted.", "success")
    return redirect(url_for("admin.quiz_edit", qid=quiz["id"]))


@bp.route("/quizzes/<int:qid>/delete", methods=["POST"])
def quiz_delete(qid):
    quiz = _quiz(qid)
    db().execute("DELETE FROM quizzes WHERE id = ?", (qid,))
    _resync(quiz["course_id"])
    log("deleted quiz", quiz["title"])
    db().commit()
    flash("Quiz deleted.", "success")
    return redirect(_assess_url(quiz["course_id"]))


@bp.route("/quizzes/<int:qid>/results")
def quiz_results(qid):
    quiz = _quiz(qid)
    course = one("SELECT * FROM courses WHERE id = ?", (quiz["course_id"],))
    attempts = rows("""SELECT a.*, s.name, s.email FROM quiz_attempts a JOIN enrollments e ON e.id = a.enrollment_id
                       JOIN students s ON s.id = e.student_id WHERE a.quiz_id = ? ORDER BY a.created_at DESC""", (qid,))
    return render_template("admin/quiz_results.html", quiz=quiz, course=course, attempts=attempts)


# ------------------------------------------------------------------ assignments

def _assignment(aid):
    a = get_or_404("SELECT * FROM assignments WHERE id = ?", (aid,))
    ensure_course_access(a["course_id"])
    return a


def _assignment_form():
    return (form_value("title"), request.form.get("instructions", "").strip(), form_value("due_date") or None,
            to_int(request.form.get("max_points"), 100, lo=1, hi=1000), 1 if request.form.get("allow_file") else 0)


@bp.route("/courses/<int:id>/assignments/new", methods=["GET", "POST"])
def assignment_new(id):
    ensure_course_access(id)
    course = get_or_404("SELECT * FROM courses WHERE id = ?", (id,))
    if request.method == "POST":
        data = _assignment_form()
        db().execute("INSERT INTO assignments (course_id, title, instructions, due_date, max_points, allow_file) "
                     "VALUES (?, ?, ?, ?, ?, ?)", (id,) + data)
        for e in rows("SELECT student_id FROM enrollments WHERE course_id = ? AND status = 'Active'", (id,)):
            notify_student(e["student_id"], "New assignment", f"“{data[0]}” was posted in {course['title']}.",
                           f"/portal/course/{id}")
        log("created assignment", data[0])
        db().commit()
        flash("Assignment created and students notified.", "success")
        return redirect(_assess_url(id))
    return render_template("admin/assignment_form.html", a=None, course=course)


@bp.route("/assignments/<int:aid>/edit", methods=["GET", "POST"])
def assignment_edit(aid):
    a = _assignment(aid)
    course = one("SELECT * FROM courses WHERE id = ?", (a["course_id"],))
    if request.method == "POST":
        db().execute("UPDATE assignments SET title = ?, instructions = ?, due_date = ?, max_points = ?, allow_file = ? "
                     "WHERE id = ?", _assignment_form() + (aid,))
        _resync(course["id"])
        db().commit()
        flash("Assignment updated.", "success")
        return redirect(_assess_url(course["id"]))
    return render_template("admin/assignment_form.html", a=a, course=course)


@bp.route("/assignments/<int:aid>/delete", methods=["POST"])
def assignment_delete(aid):
    a = _assignment(aid)
    db().execute("DELETE FROM assignments WHERE id = ?", (aid,))
    _resync(a["course_id"])
    db().commit()
    flash("Assignment deleted.", "success")
    return redirect(_assess_url(a["course_id"]))


# ------------------------------------------------------------------ grading

@bp.route("/grading")
def grading():
    status = request.args.get("status", "pending")
    frag, args = scope_sql("a.course_id")
    sql = f"""SELECT s.*, a.title AS assignment, a.max_points, a.due_date, a.course_id, c.title AS course,
                     st.name, st.email
              FROM submissions s JOIN assignments a ON a.id = s.assignment_id JOIN courses c ON c.id = a.course_id
              JOIN enrollments e ON e.id = s.enrollment_id JOIN students st ON st.id = e.student_id
              WHERE 1 = 1 {frag}"""
    sql += " AND s.score IS NULL" if status == "pending" else " AND s.score IS NOT NULL"
    sql += " ORDER BY s.submitted_at" if status == "pending" else " ORDER BY s.graded_at DESC"
    page = paginate(sql, args, per_page=15)
    pending = scalar(f"SELECT COUNT(*) FROM submissions s JOIN assignments a ON a.id = s.assignment_id "
                     f"WHERE s.score IS NULL {frag}", args)
    return render_template("admin/grading.html", page=page, status=status, pending=pending)


@bp.route("/submissions/<int:sid>/grade", methods=["POST"])
def submission_grade(sid):
    s = get_or_404("SELECT s.*, a.max_points, a.title, a.course_id FROM submissions s "
                   "JOIN assignments a ON a.id = s.assignment_id WHERE s.id = ?", (sid,))
    ensure_course_access(s["course_id"])
    score = min(to_float(request.form.get("score")), s["max_points"])
    db().execute("UPDATE submissions SET score = ?, feedback = ?, graded_at = CURRENT_TIMESTAMP, graded_by = ? "
                 "WHERE id = ?", (score, request.form.get("feedback", "").strip(), current_user()["id"], sid))
    recalc_grade(s["enrollment_id"])
    e = one("SELECT student_id FROM enrollments WHERE id = ?", (s["enrollment_id"],))
    notify_student(e["student_id"], "Assignment graded",
                   f"“{s['title']}”: {score:g}/{s['max_points']}.", f"/portal/assignment/{s['assignment_id']}")
    log("graded submission", f"{s['title']} → {score:g}/{s['max_points']}")
    db().commit()
    flash("Grade saved and student notified.", "success")
    return back(url_for("admin.grading"))
