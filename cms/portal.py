"""Student portal: learning, lessons (notes, Q&A, drip), quizzes, assignments, checkout, calendar."""
import json

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for

from .payments import (apply_coupon, find_coupon, mark_paid, record_payment, stripe_create_session, stripe_key,
                       stripe_verify)
from .uploads import delete_upload, save_upload
from .utils import (COURSE_STATS_SQL, course_outline, course_staff_ids, create_enrollment, current_user, db,
                    form_value, get_or_404, guard, has_completed, log, notify, one, promote_waitlist,
                    recalc_grade, recalc_progress, rows, safe_next, scalar, seats_taken, setting, to_int)

bp = Blueprint("portal", __name__, url_prefix="/portal")


@bp.before_request
def require_student():
    resp = guard("student")
    if resp is None and not current_user()["student_id"]:
        abort(403)
    return resp


def _sid():
    return current_user()["student_id"]


def _my_enrollment(course_id, allow_dropped=False):
    e = one("SELECT * FROM enrollments WHERE student_id = ? AND course_id = ?", (_sid(), course_id))
    if not e or (e["status"] == "Dropped" and not allow_dropped):
        return None
    return e


def _unpaid(e, course):
    """Paid course whose payment is still pending and offline payments aren't accepted → no access yet."""
    return (e["payment_status"] == "Pending" and (course["price"] or 0) > 0
            and setting("offline_payments", "1") != "1")


def _access(course_id):
    """Return (course, enrollment) or a redirect response."""
    course = get_or_404("SELECT * FROM courses WHERE id = ?", (course_id,))
    e = _my_enrollment(course_id)
    if not e:
        flash("Enroll in this course to access its content.", "info")
        return course, None, redirect(url_for("public.course", id=course_id))
    if _unpaid(e, course):
        flash("Complete your payment to unlock this course.", "warning")
        return course, e, redirect(url_for("portal.checkout", course_id=course_id))
    return course, e, None


def _next_lesson(outline):
    for m in outline:
        for l in m["lessons"]:
            if not l["done"] and not l["locked"]:
                return l
    return None


def _my_course_ids():
    return [r[0] for r in rows("SELECT course_id FROM enrollments WHERE student_id = ? AND status != 'Dropped'",
                               (_sid(),))]


def _marks(ids):
    ids = ids or [0]
    return ",".join("?" * len(ids)), ids


# ------------------------------------------------------------------ dashboard

@bp.route("/")
def home():
    sid = _sid()
    enrolled = rows("""
        SELECT e.*, c.title, c.instructor, c.category, c.level, c.duration, c.cover_path,
            (SELECT COUNT(*) FROM lessons l JOIN modules m ON m.id = l.module_id WHERE m.course_id = c.id) AS lessons_count
        FROM enrollments e JOIN courses c ON c.id = e.course_id
        WHERE e.student_id = ? AND e.status != 'Dropped'
        ORDER BY CASE e.status WHEN 'Active' THEN 0 ELSE 1 END, e.enrollment_date DESC
    """, (sid,))
    cards = []
    for e in enrolled:
        nxt = _next_lesson(course_outline(e["course_id"], e)) if e["status"] == "Active" else None
        cards.append({"e": e, "next": nxt})

    marks, ids = _marks([e["course_id"] for e in enrolled])
    announcements = rows(f"""
        SELECT a.*, c.title AS course_title FROM announcements a LEFT JOIN courses c ON c.id = a.course_id
        WHERE a.course_id IS NULL OR a.course_id IN ({marks})
        ORDER BY a.pinned DESC, a.created_at DESC LIMIT 5
    """, ids)
    sessions = rows(f"""
        SELECT ls.*, c.title AS course FROM live_sessions ls JOIN courses c ON c.id = ls.course_id
        WHERE ls.course_id IN ({marks}) AND ls.starts_at >= datetime('now', '-1 hour', 'localtime')
        ORDER BY ls.starts_at LIMIT 4
    """, ids)
    due = rows(f"""
        SELECT a.*, c.title AS course FROM assignments a JOIN courses c ON c.id = a.course_id
        WHERE a.course_id IN ({marks}) AND a.due_date >= date('now') AND NOT EXISTS (
            SELECT 1 FROM submissions s JOIN enrollments e ON e.id = s.enrollment_id
            WHERE s.assignment_id = a.id AND e.student_id = ?)
        ORDER BY a.due_date LIMIT 5
    """, ids + [sid])
    recommended = rows(f"""
        SELECT * FROM ({COURSE_STATS_SQL}) WHERE status = 'Active' AND id NOT IN
            (SELECT course_id FROM enrollments WHERE student_id = ? AND status != 'Dropped')
        ORDER BY featured DESC, enrolled DESC LIMIT 3
    """, (sid,))
    minutes = scalar("""
        SELECT COALESCE(SUM(l.duration_min), 0) FROM lesson_progress lp
        JOIN enrollments e ON e.id = lp.enrollment_id JOIN lessons l ON l.id = lp.lesson_id
        WHERE e.student_id = ?
    """, (sid,))
    stats = {
        "active": sum(1 for e in enrolled if e["status"] == "Active"),
        "completed": sum(1 for e in enrolled if e["status"] == "Completed"),
        "minutes": minutes,
        "avg": round(sum(e["progress"] or 0 for e in enrolled) / len(enrolled)) if enrolled else 0,
    }
    waitlisted = rows("SELECT w.*, c.title FROM waitlist w JOIN courses c ON c.id = w.course_id "
                      "WHERE w.student_id = ? ORDER BY w.created_at", (sid,))
    activity = _activity(sid)
    stats.update(lessons=activity["total"], streak=activity["streak"])

    # "Continue learning" hero: the active course touched most recently (or the newest enrollment).
    last_touch = {r[0]: r[1] for r in rows("""
        SELECT lp.enrollment_id, MAX(lp.completed_at) FROM lesson_progress lp
        JOIN enrollments e ON e.id = lp.enrollment_id WHERE e.student_id = ? GROUP BY lp.enrollment_id
    """, (sid,))}
    resumable = [c for c in cards if c["next"]]
    resumable.sort(key=lambda c: last_touch.get(c["e"]["id"]) or "", reverse=True)
    hero = resumable[0] if resumable else None

    quizzes_passed = scalar("""
        SELECT COUNT(DISTINCT qa.quiz_id) FROM quiz_attempts qa JOIN enrollments e ON e.id = qa.enrollment_id
        WHERE e.student_id = ? AND qa.passed = 1
    """, (sid,))
    badges = _badges(activity["total"], activity["best"], quizzes_passed, stats["completed"], len(enrolled))
    return render_template("portal/home.html", cards=cards, announcements=announcements, sessions=sessions,
                           due=due, recommended=recommended, stats=stats, waitlisted=waitlisted,
                           hero=hero, week=activity["week"], badges=badges)


def _activity(sid):
    """Lessons completed per day: total, current & best streak, and the last 7 days for a mini chart."""
    from datetime import date, timedelta
    per_day = {r[0]: r[1] for r in rows("""
        SELECT date(lp.completed_at, 'localtime') AS d, COUNT(*) FROM lesson_progress lp
        JOIN enrollments e ON e.id = lp.enrollment_id WHERE e.student_id = ? GROUP BY d
    """, (sid,)) if r[0]}
    today = date.today()
    # Current streak: consecutive days up to today (yesterday also counts, so the streak survives until midnight).
    day = today if today.isoformat() in per_day else today - timedelta(days=1)
    streak = 0
    while day.isoformat() in per_day:
        streak += 1
        day -= timedelta(days=1)
    best = run = 0
    prev = None
    for d in sorted(per_day):
        cur = date.fromisoformat(d)
        run = run + 1 if prev and cur - prev == timedelta(days=1) else 1
        best, prev = max(best, run), cur
    week = []
    for i in range(6, -1, -1):
        d = today - timedelta(days=i)
        week.append({"label": d.strftime("%a")[:2], "count": per_day.get(d.isoformat(), 0), "today": i == 0})
    peak = max([w["count"] for w in week] + [1])
    for w in week:
        w["pct"] = round(w["count"] / peak * 100)
    return {"total": sum(per_day.values()), "streak": streak, "best": max(best, streak), "week": week}


def _badges(lessons, best_streak, quizzes, completed, enrolled):
    spec = [
        ("rocket", "First steps", "Enroll in a course", enrolled >= 1),
        ("check-circle", "Getting going", "Complete your first lesson", lessons >= 1),
        ("zap", "On a roll", "Complete 10 lessons", lessons >= 10),
        ("flame", "Habit builder", "Learn 3 days in a row", best_streak >= 3),
        ("quiz", "Quiz whiz", "Pass a quiz", quizzes >= 1),
        ("award", "Graduate", "Finish a whole course", completed >= 1),
        ("trophy", "Scholar", "Complete 50 lessons", lessons >= 50),
        ("grad", "Lifelong learner", "Finish 3 courses", completed >= 3),
    ]
    return [{"icon": i, "title": t, "desc": d, "earned": bool(ok)} for i, t, d, ok in spec]


# ------------------------------------------------------------------ enrollment, waitlist, checkout

@bp.route("/enroll/<int:course_id>", methods=["POST"])
def enroll(course_id):
    course = get_or_404("SELECT * FROM courses WHERE id = ?", (course_id,))
    if (course["price"] or 0) > 0:
        return redirect(url_for("portal.checkout", course_id=course_id))
    if create_enrollment(_sid(), course_id, self_service=True):
        flash("You're enrolled! Let's start learning. 🚀", "success")
        return redirect(url_for("portal.course", id=course_id))
    return redirect(url_for("public.course", id=course_id))


@bp.route("/waitlist/<int:course_id>", methods=["POST"])
def waitlist_join(course_id):
    course = get_or_404("SELECT * FROM courses WHERE id = ?", (course_id,))
    if _my_enrollment(course_id):
        flash("You're already enrolled.", "info")
    elif course["capacity"] and seats_taken(course_id) < course["capacity"]:
        flash("Good news, seats are available. You can enroll now!", "info")
    else:
        db().execute("INSERT OR IGNORE INTO waitlist (course_id, student_id) VALUES (?, ?)", (course_id, _sid()))
        db().commit()
        pos = scalar("SELECT COUNT(*) FROM waitlist WHERE course_id = ? AND id <= "
                     "(SELECT id FROM waitlist WHERE course_id = ? AND student_id = ?)", (course_id, course_id, _sid()))
        flash(f"You're #{pos} on the waitlist. We'll enroll you automatically when a seat opens.", "success")
    return redirect(url_for("public.course", id=course_id))


@bp.route("/waitlist/<int:course_id>/leave", methods=["POST"])
def waitlist_leave(course_id):
    db().execute("DELETE FROM waitlist WHERE course_id = ? AND student_id = ?", (course_id, _sid()))
    db().commit()
    flash("You've left the waitlist.", "info")
    return redirect(safe_next(request.form.get("next")) or url_for("public.course", id=course_id))


def _payment_options():
    return {"stripe": bool(stripe_key()), "demo": setting("demo_payments", "1") == "1",
            "offline": setting("offline_payments", "1") == "1"}


def _use_coupon(coupon):
    if coupon:
        db().execute("UPDATE coupons SET used = used + 1 WHERE id = ?", (coupon["id"],))


@bp.route("/checkout/<int:course_id>", methods=["GET", "POST"])
def checkout(course_id):
    course = get_or_404("SELECT * FROM courses WHERE id = ?", (course_id,))
    price = course["price"] or 0
    existing = _my_enrollment(course_id)
    if existing and existing["payment_status"] != "Pending":
        return redirect(url_for("portal.course", id=course_id))
    if price <= 0:
        return redirect(url_for("public.course", id=course_id))
    if course["prerequisite_id"] and not has_completed(_sid(), course["prerequisite_id"]):
        flash("Complete the prerequisite course first.", "warning")
        return redirect(url_for("public.course", id=course_id))

    code = (request.values.get("coupon") or "").strip().upper()
    coupon, coupon_error = find_coupon(code, course_id)
    final, discount = apply_coupon(price, coupon)
    options = _payment_options()

    if request.method == "POST" and request.form.get("action") == "pay":
        if coupon_error:
            flash(coupon_error, "error")
            return redirect(url_for("portal.checkout", course_id=course_id, coupon=code))
        method = request.form.get("method", "")
        if final > 0 and not options.get(method):
            flash("Please choose a payment method.", "error")
            return redirect(url_for("portal.checkout", course_id=course_id, coupon=code))

        if existing:
            eid = existing["id"]
            db().execute("UPDATE enrollments SET amount = ? WHERE id = ?", (final, eid))
        else:
            eid = create_enrollment(_sid(), course_id, self_service=True, amount=final,
                                    payment_status="Pending" if final > 0 else "Free")
            if not eid:
                return redirect(url_for("public.course", id=course_id))
        code_used = coupon["code"] if coupon else None

        if final <= 0:
            pid = record_payment(eid, 0, discount, code_used, "coupon", "paid")
            db().execute("UPDATE enrollments SET payment_status = 'Free' WHERE id = ?", (eid,))
            _use_coupon(coupon)
            db().commit()
            flash("Coupon applied. You're enrolled for free! 🎉", "success")
            return redirect(url_for("portal.course", id=course_id))

        if method == "demo":
            pid = record_payment(eid, final, discount, code_used, "demo", "pending")
            mark_paid(pid, f"DEMO-{pid:06d}")
            _use_coupon(coupon)
            log("paid (demo)", f"{course['title']} {final}")
            db().commit()
            flash("Payment successful! You're enrolled. 🎉", "success")
            return redirect(url_for("portal.payment_done", pid=pid))

        if method == "offline":
            pid = record_payment(eid, final, discount, code_used, "offline", "pending")
            _use_coupon(coupon)
            for uid in [r[0] for r in rows("SELECT id FROM users WHERE role = 'admin' AND is_active = 1")]:
                notify(uid, "Offline payment pending", f"{current_user()['full_name'] or current_user()['username']}"
                       f" chose offline payment for “{course['title']}”.", "/admin/payments?status=pending",
                       email=False)
            db().commit()
            flash("You're enrolled! Your payment will be confirmed by the academy.", "success")
            return redirect(url_for("portal.payment_done", pid=pid))

        # Stripe Checkout
        pid = record_payment(eid, final, discount, code_used, "stripe", "pending")
        db().commit()
        try:
            url = stripe_create_session(
                pid, course["title"], final, current_user()["email"],
                url_for("portal.stripe_success", pid=pid, _external=True),
                url_for("portal.checkout", course_id=course_id, _external=True))
            db().commit()
            return redirect(url, code=303)
        except Exception as exc:  # network / configuration problems
            db().execute("UPDATE payments SET status = 'failed' WHERE id = ?", (pid,))
            db().commit()
            flash(f"Couldn't start the card payment: {exc}", "error")
            return redirect(url_for("portal.checkout", course_id=course_id, coupon=code))

    if request.method == "POST" and code and coupon:
        flash(f"Coupon {coupon['code']} applied.", "success")
    elif request.method == "POST" and coupon_error:
        flash(coupon_error, "error")
    return render_template("portal/checkout.html", course=course, price=price, final=final, discount=discount,
                           coupon=coupon, code=code, coupon_error=coupon_error, options=options, existing=existing)


@bp.route("/checkout/success/<int:pid>")
def stripe_success(pid):
    p = get_or_404("SELECT * FROM payments WHERE id = ? AND student_id = ?", (pid, _sid()))
    session_id = request.args.get("session_id", "")
    if p["status"] != "paid":
        try:
            ref_pid, paid = stripe_verify(session_id)
        except Exception as exc:
            flash(f"We couldn't verify the payment yet: {exc}", "error")
            return redirect(url_for("portal.payments"))
        if ref_pid != pid or not paid:
            flash("The payment hasn't completed.", "warning")
            return redirect(url_for("portal.payments"))
        mark_paid(pid, session_id)
        if p["coupon_code"]:
            db().execute("UPDATE coupons SET used = used + 1 WHERE upper(code) = ?", (p["coupon_code"].upper(),))
        log("paid (stripe)", f"{p['course_title']} {p['amount']}")
        db().commit()
        flash("Payment successful! You're enrolled. 🎉", "success")
    return redirect(url_for("portal.payment_done", pid=pid))


@bp.route("/payment/<int:pid>")
def payment_done(pid):
    p = get_or_404("SELECT * FROM payments WHERE id = ? AND student_id = ?", (pid, _sid()))
    return render_template("portal/payment_done.html", p=p)


@bp.route("/payments")
def payments():
    items = rows("SELECT * FROM payments WHERE student_id = ? ORDER BY id DESC", (_sid(),))
    pending = rows("""SELECT e.*, c.title FROM enrollments e JOIN courses c ON c.id = e.course_id
                      WHERE e.student_id = ? AND e.payment_status = 'Pending' AND e.status != 'Dropped'""", (_sid(),))
    return render_template("portal/payments.html", items=items, pending=pending)


# ------------------------------------------------------------------ course & lessons

@bp.route("/course/<int:id>")
def course(id):
    course, e, resp = _access(id)
    if resp:
        return resp
    outline = course_outline(id, e)
    announcements = rows("SELECT * FROM announcements WHERE course_id = ? ORDER BY pinned DESC, created_at DESC",
                         (id,))
    review = one("SELECT * FROM reviews WHERE course_id = ? AND student_id = ?", (id, _sid()))
    total = sum(len(m["lessons"]) for m in outline)
    done = sum(1 for m in outline for l in m["lessons"] if l["done"])
    quizzes = rows("""SELECT q.*, (SELECT COUNT(*) FROM quiz_questions WHERE quiz_id = q.id) AS questions,
                             (SELECT MAX(percent) FROM quiz_attempts WHERE quiz_id = q.id AND enrollment_id = ?) AS best,
                             (SELECT COUNT(*) FROM quiz_attempts WHERE quiz_id = q.id AND enrollment_id = ?) AS attempts,
                             (SELECT MAX(passed) FROM quiz_attempts WHERE quiz_id = q.id AND enrollment_id = ?) AS passed
                      FROM quizzes q WHERE q.course_id = ? ORDER BY q.position, q.id""", (e["id"], e["id"], e["id"], id))
    assignments = rows("""SELECT a.*, s.submitted_at, s.score, s.graded_at FROM assignments a
                          LEFT JOIN submissions s ON s.assignment_id = a.id AND s.enrollment_id = ?
                          WHERE a.course_id = ? ORDER BY COALESCE(a.due_date, '9999'), a.id""", (e["id"], id))
    sessions = rows("""SELECT ls.*, a.status AS attendance FROM live_sessions ls
                       LEFT JOIN attendance a ON a.session_id = ls.id AND a.enrollment_id = ?
                       WHERE ls.course_id = ? ORDER BY ls.starts_at""", (e["id"], id))
    return render_template("portal/course.html", course=course, e=e, outline=outline,
                           announcements=announcements, review=review, total=total, done=done,
                           next_lesson=_next_lesson(outline), quizzes=quizzes, assignments=assignments,
                           sessions=sessions)


@bp.route("/lesson/<int:lid>")
def lesson_short(lid):
    l = get_or_404("SELECT l.id, m.course_id FROM lessons l JOIN modules m ON m.id = l.module_id WHERE l.id = ?",
                   (lid,))
    return redirect(url_for("portal.lesson", id=l["course_id"], lid=lid))


def _threads(lid):
    out = []
    for q in rows("""SELECT q.*, COALESCE(u.full_name, u.username, 'Deleted user') AS author, u.role AS author_role,
                            u.avatar_path FROM questions q LEFT JOIN users u ON u.id = q.user_id
                     WHERE q.lesson_id = ? AND q.parent_id IS NULL ORDER BY q.created_at DESC""", (lid,)):
        replies = rows("""SELECT r.*, COALESCE(u.full_name, u.username, 'Deleted user') AS author,
                                 u.role AS author_role, u.avatar_path
                          FROM questions r LEFT JOIN users u ON u.id = r.user_id
                          WHERE r.parent_id = ? ORDER BY r.created_at""", (q["id"],))
        out.append({"q": q, "replies": replies})
    return out


@bp.route("/course/<int:id>/lesson/<int:lid>")
def lesson(id, lid):
    course, e, resp = _access(id)
    if resp:
        return resp
    outline = course_outline(id, e)
    flat = [l for m in outline for l in m["lessons"]]
    idx = next((i for i, l in enumerate(flat) if l["id"] == lid), None)
    if idx is None:
        abort(404)
    current = flat[idx]
    module = next(m["module"] for m in outline if any(l["id"] == lid for l in m["lessons"]))
    note = one("SELECT * FROM lesson_notes WHERE enrollment_id = ? AND lesson_id = ?", (e["id"], lid))
    return render_template("portal/lesson.html", course=course, e=e, outline=outline, lesson=current,
                           module=module, prev=flat[idx - 1] if idx > 0 else None,
                           next=flat[idx + 1] if idx + 1 < len(flat) else None,
                           position=idx + 1, total=len(flat), note=note, threads=_threads(lid))


def _lesson_and_enrollment(lid):
    lesson = get_or_404("SELECT l.*, m.course_id FROM lessons l JOIN modules m ON m.id = l.module_id "
                        "WHERE l.id = ?", (lid,))
    e = _my_enrollment(lesson["course_id"])
    if not e:
        abort(403)
    return lesson, e


@bp.route("/lesson/<int:lid>/toggle", methods=["POST"])
def lesson_toggle(lid):
    lesson, e = _lesson_and_enrollment(lid)
    item = next((l for m in course_outline(lesson["course_id"], e) for l in m["lessons"] if l["id"] == lid), None)
    if item and item["locked"]:
        flash("This lesson isn't unlocked yet.", "warning")
        return redirect(url_for("portal.course", id=lesson["course_id"]))
    if one("SELECT 1 FROM lesson_progress WHERE enrollment_id = ? AND lesson_id = ?", (e["id"], lid)):
        db().execute("DELETE FROM lesson_progress WHERE enrollment_id = ? AND lesson_id = ?", (e["id"], lid))
        completed_now = False
    else:
        db().execute("INSERT INTO lesson_progress (enrollment_id, lesson_id) VALUES (?, ?)", (e["id"], lid))
        completed_now = True
    recalc_progress(e["id"])
    db().commit()

    updated = one("SELECT * FROM enrollments WHERE id = ?", (e["id"],))
    if updated["status"] == "Completed" and e["status"] != "Completed":
        flash("🎉 Congratulations! You completed the course. Your certificate is ready.", "success")
        return redirect(url_for("portal.course", id=lesson["course_id"]))

    if completed_now and request.form.get("advance"):
        nxt = _next_lesson(course_outline(lesson["course_id"], updated))
        if nxt:
            return redirect(url_for("portal.lesson", id=lesson["course_id"], lid=nxt["id"]))
    return redirect(safe_next(request.form.get("next")) or url_for("portal.lesson", id=lesson["course_id"], lid=lid))


@bp.route("/lesson/<int:lid>/note", methods=["POST"])
def lesson_note(lid):
    lesson, e = _lesson_and_enrollment(lid)
    db().execute("""INSERT INTO lesson_notes (enrollment_id, lesson_id, body, updated_at)
                    VALUES (?, ?, ?, CURRENT_TIMESTAMP)
                    ON CONFLICT(enrollment_id, lesson_id) DO UPDATE SET body = excluded.body,
                    updated_at = CURRENT_TIMESTAMP""", (e["id"], lid, request.form.get("body", "")[:20000]))
    db().commit()
    if request.headers.get("X-Requested-With") == "fetch":
        return {"ok": True}
    flash("Note saved.", "success")
    return redirect(url_for("portal.lesson", id=lesson["course_id"], lid=lid) + "#notes")


@bp.route("/lesson/<int:lid>/bookmark", methods=["POST"])
def lesson_bookmark(lid):
    lesson, e = _lesson_and_enrollment(lid)
    db().execute("""INSERT INTO lesson_notes (enrollment_id, lesson_id, bookmarked) VALUES (?, ?, 1)
                    ON CONFLICT(enrollment_id, lesson_id) DO UPDATE SET bookmarked = 1 - bookmarked""", (e["id"], lid))
    db().commit()
    return redirect(safe_next(request.form.get("next")) or url_for("portal.lesson", id=lesson["course_id"], lid=lid))


@bp.route("/lesson/<int:lid>/ask", methods=["POST"])
def lesson_ask(lid):
    lesson, e = _lesson_and_enrollment(lid)
    body = request.form.get("body", "").strip()[:4000]
    parent_id = to_int(request.form.get("parent_id"), 0) or None
    anchor = "#qa"
    if body:
        parent = None
        if parent_id:
            parent = one("SELECT * FROM questions WHERE id = ? AND lesson_id = ? AND parent_id IS NULL",
                         (parent_id, lid))
            if not parent:
                abort(404)
        qid = db().execute("INSERT INTO questions (lesson_id, parent_id, user_id, body) VALUES (?, ?, ?, ?)",
                           (lid, parent_id, current_user()["id"], body)).lastrowid
        link = f"/portal/lesson/{lid}#qa-{parent_id or qid}"
        if parent:
            if parent["user_id"] and parent["user_id"] != current_user()["id"]:
                notify(parent["user_id"], "New reply to your question", f"On “{lesson['title']}”: {body[:200]}", link)
            anchor = f"#qa-{parent_id}"
        else:
            for uid in course_staff_ids(lesson["course_id"]):
                notify(uid, "New student question", f"On “{lesson['title']}”: {body[:200]}", "/admin/qa")
            anchor = f"#qa-{qid}"
        db().commit()
        flash("Posted.", "success")
    return redirect(url_for("portal.lesson", id=lesson["course_id"], lid=lid) + anchor)


@bp.route("/question/<int:qid>/delete", methods=["POST"])
def question_delete(qid):
    q = get_or_404("SELECT q.*, m.course_id FROM questions q JOIN lessons l ON l.id = q.lesson_id "
                   "JOIN modules m ON m.id = l.module_id WHERE q.id = ?", (qid,))
    if q["user_id"] != current_user()["id"]:
        abort(403)
    db().execute("DELETE FROM questions WHERE id = ?", (qid,))
    db().commit()
    return redirect(url_for("portal.lesson", id=q["course_id"], lid=q["lesson_id"]) + "#qa")


@bp.route("/notes")
def notes():
    q = request.args.get("q", "").strip()
    only = request.args.get("bookmarked") == "1"
    sql = """SELECT n.*, l.title AS lesson, m.course_id, c.title AS course FROM lesson_notes n
             JOIN enrollments e ON e.id = n.enrollment_id JOIN lessons l ON l.id = n.lesson_id
             JOIN modules m ON m.id = l.module_id JOIN courses c ON c.id = m.course_id
             WHERE e.student_id = ? AND (COALESCE(n.body, '') != '' OR n.bookmarked = 1)"""
    args = [_sid()]
    if q:
        sql += " AND (n.body LIKE ? OR l.title LIKE ?)"
        args += [f"%{q}%"] * 2
    if only:
        sql += " AND n.bookmarked = 1"
    items = rows(sql + " ORDER BY c.title, n.updated_at DESC", args)
    return render_template("portal/notes.html", items=items, q=q, only=only)


@bp.route("/search")
def search():
    """Search inside the lessons of my courses."""
    q = request.args.get("q", "").strip()
    results = []
    if q:
        marks, ids = _marks(_my_course_ids())
        results = rows(f"""SELECT l.id, l.title, l.content, m.title AS module, m.course_id, c.title AS course
                           FROM lessons l JOIN modules m ON m.id = l.module_id JOIN courses c ON c.id = m.course_id
                           WHERE m.course_id IN ({marks}) AND (l.title LIKE ? OR l.content LIKE ?)
                           ORDER BY c.title, m.position, l.position LIMIT 50""", ids + [f"%{q}%"] * 2)
    return render_template("portal/search.html", q=q, results=results)


# ------------------------------------------------------------------ quizzes

def _quiz_access(qid):
    quiz = get_or_404("SELECT * FROM quizzes WHERE id = ?", (qid,))
    course, e, resp = _access(quiz["course_id"])
    if resp:
        return None, None, None, resp
    return quiz, course, e, None


@bp.route("/quiz/<int:qid>", methods=["GET", "POST"])
def quiz(qid):
    quiz, course, e, resp = _quiz_access(qid)
    if resp:
        return resp
    questions = [dict(q, options=json.loads(q["options"])) for q in
                 rows("SELECT * FROM quiz_questions WHERE quiz_id = ? ORDER BY position, id", (qid,))]
    attempts = rows("SELECT * FROM quiz_attempts WHERE quiz_id = ? AND enrollment_id = ? ORDER BY id DESC",
                    (qid, e["id"]))
    left = None if not quiz["max_attempts"] else max(0, quiz["max_attempts"] - len(attempts))
    if request.method == "POST":
        if left == 0:
            flash("You've used all your attempts for this quiz.", "warning")
            return redirect(url_for("portal.quiz", qid=qid))
        if not questions:
            abort(400)
        answers, score, total = {}, 0, 0
        for q in questions:
            pick = to_int(request.form.get(f"q{q['id']}"), -1)
            answers[str(q["id"])] = pick
            total += q["points"]
            if pick == q["correct"]:
                score += q["points"]
        percent = round(score * 100 / total, 1) if total else 0
        passed = 1 if percent >= quiz["pass_mark"] else 0
        aid = db().execute("INSERT INTO quiz_attempts (quiz_id, enrollment_id, score, total, percent, passed, answers) "
                           "VALUES (?, ?, ?, ?, ?, ?, ?)",
                           (qid, e["id"], score, total, percent, passed, json.dumps(answers))).lastrowid
        recalc_progress(e["id"])
        recalc_grade(e["id"])
        log("took quiz", f"{quiz['title']}: {percent:g}%")
        db().commit()
        return redirect(url_for("portal.quiz_result", aid=aid))
    return render_template("portal/quiz.html", quiz=quiz, course=course, questions=questions,
                           attempts=attempts, left=left)


@bp.route("/quiz/attempt/<int:aid>")
def quiz_result(aid):
    attempt = get_or_404("SELECT * FROM quiz_attempts WHERE id = ?", (aid,))
    quiz, course, e, resp = _quiz_access(attempt["quiz_id"])
    if resp:
        return resp
    if attempt["enrollment_id"] != e["id"]:
        abort(403)
    answers = json.loads(attempt["answers"] or "{}")
    used = scalar("SELECT COUNT(*) FROM quiz_attempts WHERE quiz_id = ? AND enrollment_id = ?", (quiz["id"], e["id"]))
    left = None if not quiz["max_attempts"] else max(0, quiz["max_attempts"] - used)
    reveal = bool(attempt["passed"]) or left == 0
    questions = []
    for q in rows("SELECT * FROM quiz_questions WHERE quiz_id = ? ORDER BY position, id", (quiz["id"],)):
        pick = answers.get(str(q["id"]), -1)
        questions.append(dict(q, options=json.loads(q["options"]), pick=pick, right=pick == q["correct"]))
    return render_template("portal/quiz_result.html", quiz=quiz, course=course, attempt=attempt,
                           questions=questions, reveal=reveal, left=left)


# ------------------------------------------------------------------ assignments

@bp.route("/assignment/<int:aid>", methods=["GET", "POST"])
def assignment(aid):
    a = get_or_404("SELECT * FROM assignments WHERE id = ?", (aid,))
    course, e, resp = _access(a["course_id"])
    if resp:
        return resp
    sub = one("SELECT * FROM submissions WHERE assignment_id = ? AND enrollment_id = ?", (aid, e["id"]))
    if request.method == "POST":
        if sub and sub["score"] is not None:
            flash("This assignment has already been graded.", "warning")
            return redirect(url_for("portal.assignment", aid=aid))
        body = request.form.get("body", "").strip()[:50000]
        file = request.files.get("file") if a["allow_file"] else None
        stored = name = None
        if file and file.filename:
            try:
                stored, name, _size = save_upload(file, "submissions")
            except ValueError as exc:
                flash(str(exc), "error")
                return redirect(url_for("portal.assignment", aid=aid))
        if not body and not stored and not (sub and sub["file_path"]):
            flash("Write an answer or attach a file.", "error")
            return redirect(url_for("portal.assignment", aid=aid))
        if sub:
            if stored and sub["file_path"]:
                delete_upload("submissions", sub["file_path"])
            db().execute("UPDATE submissions SET body = ?, file_path = COALESCE(?, file_path), "
                         "file_name = COALESCE(?, file_name), submitted_at = CURRENT_TIMESTAMP WHERE id = ?",
                         (body, stored, name, sub["id"]))
        else:
            db().execute("INSERT INTO submissions (assignment_id, enrollment_id, body, file_path, file_name) "
                         "VALUES (?, ?, ?, ?, ?)", (aid, e["id"], body, stored, name))
        who = current_user()["full_name"] or current_user()["username"]
        for uid in course_staff_ids(a["course_id"]):
            notify(uid, "New submission", f"{who} submitted “{a['title']}”.", "/admin/grading", email=False)
        db().commit()
        flash("Submission saved. You can update it until it's graded.", "success")
        return redirect(url_for("portal.assignment", aid=aid))
    return render_template("portal/assignment.html", a=a, course=course, sub=sub)


# ------------------------------------------------------------------ misc

@bp.route("/course/<int:id>/review", methods=["POST"])
def review(id):
    if not _my_enrollment(id):
        abort(403)
    rating = to_int(request.form.get("rating"), 0, lo=0, hi=5)
    if rating < 1:
        flash("Please choose a star rating.", "error")
        return redirect(url_for("portal.course", id=id))
    db().execute("""
        INSERT INTO reviews (course_id, student_id, rating, comment) VALUES (?, ?, ?, ?)
        ON CONFLICT(course_id, student_id) DO UPDATE SET rating = excluded.rating,
            comment = excluded.comment, created_at = CURRENT_TIMESTAMP
    """, (id, _sid(), rating, form_value("comment")[:1000]))
    log("reviewed course", f"course #{id}: {rating}★")
    db().commit()
    flash("Thanks for your review!", "success")
    return redirect(url_for("portal.course", id=id))


@bp.route("/course/<int:id>/leave", methods=["POST"])
def leave(id):
    e = _my_enrollment(id)
    if e:
        db().execute("UPDATE enrollments SET status = 'Dropped' WHERE id = ?", (e["id"],))
        log("left course", f"course #{id}")
        db().commit()
        promote_waitlist(id)
        flash("You have left the course. You can re-enroll anytime.", "info")
    return redirect(url_for("portal.home"))


@bp.route("/certificates")
def certificates():
    certs = rows("""
        SELECT e.*, c.title, c.instructor FROM enrollments e JOIN courses c ON c.id = e.course_id
        WHERE e.student_id = ? AND e.status = 'Completed' AND e.certificate_code IS NOT NULL
        ORDER BY e.completed_at DESC
    """, (_sid(),))
    return render_template("portal/certificates.html", certs=certs)


@bp.route("/calendar")
def calendar_view():
    from .admin.schedule import calendar_context
    ctx = calendar_context(_my_course_ids(), lambda kind, r: {
        "session": lambda: url_for("portal.course", id=r["course_id"]) + "#sessions",
        "assignment": lambda: url_for("portal.assignment", aid=r["id"]),
        "course": lambda: url_for("portal.course", id=r["id"]),
    }[kind]())
    return render_template("portal/calendar.html", **ctx)
