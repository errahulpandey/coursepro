import io
import json


def _enroll(client, conn, helpers, **course_kw):
    sid, uid = helpers["student"](conn)
    cid = helpers["course"](conn, **course_kw)
    client.login("neha", "nehapass1")
    r = client.post(f"/portal/enroll/{cid}")
    assert r.status_code == 302
    eid = conn.execute("SELECT id FROM enrollments WHERE student_id = ? AND course_id = ?", (sid, cid)).fetchone()[0]
    return sid, uid, cid, eid


def _lessons(conn, cid):
    return [r[0] for r in conn.execute("SELECT l.id FROM lessons l JOIN modules m ON m.id = l.module_id "
                                       "WHERE m.course_id = ? ORDER BY l.position", (cid,))]


def test_markdown_lesson_and_completion(client, conn, helpers):
    sid, uid, cid, eid = _enroll(client, conn, helpers)
    l1, l2 = _lessons(conn, cid)
    page = client.get(f"/portal/course/{cid}/lesson/{l1}")
    assert b"<strong>bold</strong>" in page.data
    client.post(f"/portal/lesson/{l1}/toggle")
    assert conn.execute("SELECT progress FROM enrollments WHERE id = ?", (eid,)).fetchone()[0] == 50
    client.post(f"/portal/lesson/{l2}/toggle")
    row = conn.execute("SELECT status, certificate_code FROM enrollments WHERE id = ?", (eid,)).fetchone()
    assert row[0] == "Completed" and row[1]
    assert conn.execute("SELECT COUNT(*) FROM notifications WHERE user_id = ? AND title LIKE '%Certificate%'",
                        (uid,)).fetchone()[0] == 1


def test_quiz_attempt_grades_and_limits(client, conn, helpers):
    sid, uid, cid, eid = _enroll(client, conn, helpers)
    qid = conn.execute("INSERT INTO quizzes (course_id, title, pass_mark, max_attempts) VALUES (?, 'Q', 50, 2)",
                       (cid,)).lastrowid
    q1 = conn.execute("INSERT INTO quiz_questions (quiz_id, text, options, correct, points) VALUES (?, '1+1', ?, 1, 1)",
                      (qid, json.dumps(["1", "2", "3"]))).lastrowid
    q2 = conn.execute("INSERT INTO quiz_questions (quiz_id, text, options, correct, points) VALUES (?, '2+2', ?, 0, 1)",
                      (qid, json.dumps(["4", "5"]))).lastrowid
    conn.commit()
    r = client.post(f"/portal/quiz/{qid}", {f"q{q1}": "1", f"q{q2}": "1"})
    assert r.status_code == 302
    att = conn.execute("SELECT percent, passed FROM quiz_attempts WHERE enrollment_id = ?", (eid,)).fetchone()
    assert att[0] == 50 and att[1] == 1
    e = conn.execute("SELECT score, grade, progress FROM enrollments WHERE id = ?", (eid,)).fetchone()
    assert e[0] == 50 and e[1] == "D" and e[2] == 33  # 1 of 3 items (2 lessons + 1 quiz)
    client.post(f"/portal/quiz/{qid}", {f"q{q1}": "1", f"q{q2}": "0"})
    client.post(f"/portal/quiz/{qid}", {f"q{q1}": "1", f"q{q2}": "0"})  # third attempt is refused
    assert conn.execute("SELECT COUNT(*) FROM quiz_attempts WHERE enrollment_id = ?", (eid,)).fetchone()[0] == 2
    assert conn.execute("SELECT grade FROM enrollments WHERE id = ?", (eid,)).fetchone()[0] == "A+"


def test_assignment_submit_and_grade(client, conn, helpers):
    sid, uid, cid, eid = _enroll(client, conn, helpers)
    aid = conn.execute("INSERT INTO assignments (course_id, title, max_points, allow_file) VALUES (?, 'Essay', 20, 1)",
                       (cid,)).lastrowid
    conn.commit()
    r = client.post(f"/portal/assignment/{aid}", {"body": "My essay", "file": (io.BytesIO(b"%PDF-1.4"), "essay.pdf")},
                    content_type="multipart/form-data")
    assert r.status_code == 302
    sub = conn.execute("SELECT id, file_name FROM submissions WHERE enrollment_id = ?", (eid,)).fetchone()
    assert sub[1] == "essay.pdf"
    client.logout()

    helpers["user"](conn, "boss")
    client.admin_login("boss", "secret123")
    assert b"My essay" in client.get("/admin/grading").data
    client.post(f"/admin/submissions/{sub[0]}/grade", {"score": "15", "feedback": "Nice"})
    e = conn.execute("SELECT score, grade FROM enrollments WHERE id = ?", (eid,)).fetchone()
    assert e[0] == 75 and e[1] == "B"
    assert conn.execute("SELECT COUNT(*) FROM notifications WHERE user_id = ? AND title = 'Assignment graded'",
                        (uid,)).fetchone()[0] == 1


def test_notes_bookmarks_and_qa(client, conn, helpers):
    staff = helpers["user"](conn, "boss")
    sid, uid, cid, eid = _enroll(client, conn, helpers)
    l1 = _lessons(conn, cid)[0]
    client.post(f"/portal/lesson/{l1}/note", {"body": "remember this"})
    client.post(f"/portal/lesson/{l1}/bookmark")
    assert b"remember this" in client.get("/portal/notes?bookmarked=1").data
    client.post(f"/portal/lesson/{l1}/ask", {"body": "What is a variable?"})
    assert conn.execute("SELECT COUNT(*) FROM notifications WHERE user_id = ?", (staff,)).fetchone()[0] == 1
    qid = conn.execute("SELECT id FROM questions").fetchone()[0]
    client.logout()
    client.admin_login("boss", "secret123")
    assert b"What is a variable?" in client.get("/admin/qa").data
    client.post(f"/admin/qa/{qid}/reply", {"body": "A named value"})
    assert conn.execute("SELECT COUNT(*) FROM notifications WHERE user_id = ? AND title LIKE '%answered%'",
                        (uid,)).fetchone()[0] == 1


def test_drip_lesson_is_locked(client, conn, helpers):
    sid, uid, cid, eid = _enroll(client, conn, helpers)
    l2 = _lessons(conn, cid)[1]
    conn.execute("UPDATE lessons SET unlock_after_days = 7 WHERE id = ?", (l2,))
    conn.commit()
    assert b"This lesson unlocks on" in client.get(f"/portal/course/{cid}/lesson/{l2}").data
    client.post(f"/portal/lesson/{l2}/toggle")
    assert conn.execute("SELECT COUNT(*) FROM lesson_progress WHERE lesson_id = ?", (l2,)).fetchone()[0] == 0


def test_prerequisite_blocks_enrollment(client, conn, helpers):
    sid, uid = helpers["student"](conn)
    first = helpers["course"](conn, "Intro")
    second = helpers["course"](conn, "Advanced")
    conn.execute("UPDATE courses SET prerequisite_id = ? WHERE id = ?", (first, second))
    conn.commit()
    client.login("neha", "nehapass1")
    client.post(f"/portal/enroll/{second}")
    assert conn.execute("SELECT COUNT(*) FROM enrollments WHERE course_id = ?", (second,)).fetchone()[0] == 0


def test_waitlist_promotion(client, conn, helpers):
    cid = helpers["course"](conn, "Tiny", capacity=1)
    a_sid, _ = helpers["student"](conn, "Amy Fox", "amy@example.com", "amypass11")
    b_sid, b_uid = helpers["student"](conn, "Ben Cole", "ben@example.com", "benpass11")
    client.login("amy", "amypass11")
    client.post(f"/portal/enroll/{cid}")
    client.logout()
    client.login("ben", "benpass11")
    client.post(f"/portal/waitlist/{cid}")
    assert conn.execute("SELECT COUNT(*) FROM waitlist").fetchone()[0] == 1
    client.logout()
    client.login("amy", "amypass11")
    client.post(f"/portal/course/{cid}/leave")
    assert conn.execute("SELECT status FROM enrollments WHERE student_id = ? AND course_id = ?",
                        (b_sid, cid)).fetchone()[0] == "Active"
    assert conn.execute("SELECT COUNT(*) FROM waitlist").fetchone()[0] == 0


def test_lesson_search_and_calendar(client, conn, helpers):
    sid, uid, cid, eid = _enroll(client, conn, helpers)
    conn.execute("INSERT INTO live_sessions (course_id, title, starts_at) VALUES (?, 'Kickoff', datetime('now', '+1 day'))",
                 (cid,))
    conn.commit()
    assert b"Lesson 1" in client.get("/portal/search?q=bold").data
    assert b"Kickoff" in client.get("/portal/calendar").data
    assert b"Kickoff" in client.get("/portal/").data


def test_portal_dashboard_streak_badges_and_pages(client, conn, helpers):
    sid, uid, cid, eid = _enroll(client, conn, helpers)
    l1, l2 = _lessons(conn, cid)
    home = client.get("/portal/")
    assert home.status_code == 200 and b"Continue where you left off" in home.data and b"Achievements" in home.data
    # Lessons done yesterday and today -> 2-day streak, "Getting going" badge earned.
    conn.execute("INSERT INTO lesson_progress (enrollment_id, lesson_id, completed_at) "
                 "VALUES (?, ?, datetime('now', 'localtime', '-1 day'))", (eid, l1))
    conn.execute("INSERT INTO lesson_progress (enrollment_id, lesson_id, completed_at) "
                 "VALUES (?, ?, datetime('now', 'localtime'))", (eid, l2))
    conn.commit()
    home = client.get("/portal/").get_data(as_text=True)
    assert "2-day streak" in home
    assert 'px-badge earned" title="Complete your first lesson"' in home
    for url in (f"/portal/course/{cid}", f"/portal/course/{cid}/lesson/{l1}", "/portal/certificates",
                "/portal/notes", "/portal/calendar", "/portal/payments"):
        assert client.get(url).status_code == 200, url
