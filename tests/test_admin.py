import io

import cms.api


def _admin(client, conn, helpers):
    helpers["user"](conn, "boss")
    client.admin_login("boss", "secret123")


def test_every_admin_page_renders(client, conn, helpers):
    _admin(client, conn, helpers)
    sid, _ = helpers["student"](conn)
    cid = helpers["course"](conn)
    conn.execute("INSERT INTO enrollments (student_id, course_id, status, progress, payment_status, amount) "
                 "VALUES (?, ?, 'Active', 0, 'Free', 0)", (sid, cid))
    qid = conn.execute("INSERT INTO quizzes (course_id, title) VALUES (?, 'Quiz')", (cid,)).lastrowid
    aid = conn.execute("INSERT INTO assignments (course_id, title) VALUES (?, 'Task')", (cid,)).lastrowid
    lsid = conn.execute("INSERT INTO live_sessions (course_id, title, starts_at) VALUES (?, 'Live', '2030-01-01 10:00')",
                        (cid,)).lastrowid
    lid = conn.execute("SELECT id FROM lessons LIMIT 1").fetchone()[0]
    conn.commit()
    pages = ["/admin/", "/admin/reports", "/admin/calendar", "/admin/courses", "/admin/courses/new",
             f"/admin/courses/{cid}"] + [f"/admin/courses/{cid}?tab={t}" for t in
                                         ("curriculum", "assessments", "sessions", "students", "reviews",
                                          "announcements")] + [
             f"/admin/courses/{cid}/edit", f"/admin/lessons/{lid}/edit", f"/admin/quizzes/{qid}",
             f"/admin/quizzes/{qid}/results", f"/admin/courses/{cid}/assignments/new", f"/admin/assignments/{aid}/edit",
             f"/admin/sessions/{lsid}/attendance", "/admin/grading", "/admin/students", f"/admin/students/{sid}",
             f"/admin/students/{sid}/report", "/admin/enrollments", "/admin/announcements", "/admin/reviews",
             "/admin/qa", "/admin/email", "/admin/email/log", "/admin/coupons", "/admin/payments", "/admin/trash",
             "/admin/users", "/admin/activity", "/account", "/notifications"] + [
             f"/admin/settings?tab={t}" for t in ("general", "appearance", "email", "payments", "data")]
    for url in pages:
        r = client.get(url)
        assert r.status_code == 200, (url, r.status_code)


def test_every_portal_and_public_page_renders(client, conn, helpers):
    sid, _ = helpers["student"](conn)
    cid = helpers["course"](conn)
    client.login("neha", "nehapass1")
    client.post(f"/portal/enroll/{cid}")
    lid = conn.execute("SELECT id FROM lessons LIMIT 1").fetchone()[0]
    for url in ["/", "/catalog", f"/catalog/{cid}", "/verify", "/portal/", f"/portal/course/{cid}",
                f"/portal/course/{cid}/lesson/{lid}", "/portal/notes", "/portal/search?q=x", "/portal/calendar",
                "/portal/payments", "/portal/certificates", "/account", "/notifications"]:
        r = client.get(url)
        assert r.status_code == 200, (url, r.status_code)


def test_quiz_builder(client, conn, helpers):
    _admin(client, conn, helpers)
    cid = helpers["course"](conn)
    r = client.post(f"/admin/courses/{cid}/quizzes/new", {"title": "Check"})
    qid = int(r.headers["Location"].rstrip("/").split("/")[-1])
    client.c.post(f"/admin/quizzes/{qid}/questions", data={
        "_csrf": client._token(), "text": "Capital of France?", "options": ["Rome", "", "Paris", ""], "correct": "2",
        "points": "2"})
    row = conn.execute("SELECT options, correct, points FROM quiz_questions").fetchone()
    assert row == ('["Rome", "Paris"]', 1, 2)


def test_trash_and_restore_course(client, conn, helpers):
    _admin(client, conn, helpers)
    sid, _ = helpers["student"](conn)
    cid = helpers["course"](conn, "Precious")
    conn.execute("INSERT INTO enrollments (student_id, course_id, status, progress) VALUES (?, ?, 'Active', 0)",
                 (sid, cid))
    conn.commit()
    client.post(f"/admin/courses/{cid}/delete")
    assert conn.execute("SELECT COUNT(*) FROM courses WHERE id = ?", (cid,)).fetchone()[0] == 0
    tid = conn.execute("SELECT id FROM trash").fetchone()[0]
    client.post(f"/admin/trash/{tid}/restore")
    assert conn.execute("SELECT title FROM courses WHERE id = ?", (cid,)).fetchone()[0] == "Precious"
    assert conn.execute("SELECT COUNT(*) FROM lessons l JOIN modules m ON m.id = l.module_id WHERE m.course_id = ?",
                        (cid,)).fetchone()[0] == 2
    assert conn.execute("SELECT COUNT(*) FROM enrollments WHERE course_id = ?", (cid,)).fetchone()[0] == 1


def test_trash_and_restore_student_with_login(client, conn, helpers):
    _admin(client, conn, helpers)
    sid, uid = helpers["student"](conn)
    client.post(f"/admin/students/{sid}/delete")
    assert conn.execute("SELECT COUNT(*) FROM users WHERE id = ?", (uid,)).fetchone()[0] == 0
    tid = conn.execute("SELECT id FROM trash").fetchone()[0]
    client.post(f"/admin/trash/{tid}/restore")
    assert conn.execute("SELECT COUNT(*) FROM users WHERE id = ?", (uid,)).fetchone()[0] == 1


def test_theme_setting_changes_css_variables(client, conn, helpers):
    _admin(client, conn, helpers)
    client.post("/admin/settings", {"section": "appearance", "theme": "ocean"})
    assert b"--brand: #2563eb" in client.get("/").data


def test_secrets_are_not_redisplayed(client, conn, helpers):
    _admin(client, conn, helpers)
    client.post("/admin/settings", {"section": "payments", "stripe_secret_key": "sk_test_SUPERSECRET"})
    page = client.get("/admin/settings?tab=payments").data
    assert b"SUPERSECRET" not in page and b"saved" in page
    client.post("/admin/settings", {"section": "payments", "stripe_secret_key": ""})  # blank keeps it
    assert conn.execute("SELECT value FROM settings WHERE key = 'stripe_secret_key'").fetchone()[0] == "sk_test_SUPERSECRET"


def test_lesson_file_upload_and_access_control(client, conn, helpers):
    _admin(client, conn, helpers)
    helpers["course"](conn)
    lid = conn.execute("SELECT id FROM lessons LIMIT 1").fetchone()[0]
    client.post(f"/admin/lessons/{lid}/edit", {"title": "Lesson 1", "content": "x", "duration_min": "5",
                                               "files": (io.BytesIO(b"hello"), "notes.pdf")},
                content_type="multipart/form-data")
    path = conn.execute("SELECT file_path FROM lesson_files").fetchone()[0]
    assert client.get(f"/media/lessons/{path}").status_code == 200
    client.logout()
    helpers["student"](conn)
    client.login("neha", "nehapass1")
    assert client.get(f"/media/lessons/{path}").status_code in (403, 404)  # not enrolled


def test_bulk_email_and_log(client, conn, helpers):
    _admin(client, conn, helpers)
    helpers["student"](conn)
    client.post("/admin/email", {"audience": "all", "subject": "Hello", "body": "Hi {name}"})
    row = conn.execute("SELECT recipient, body, status FROM email_log").fetchone()
    assert row == ("neha@example.com", "Hi Neha Verma", "logged")


def test_announcement_notifies_students(client, conn, helpers):
    _admin(client, conn, helpers)
    sid, uid = helpers["student"](conn)
    cid = helpers["course"](conn)
    conn.execute("INSERT INTO enrollments (student_id, course_id, status) VALUES (?, ?, 'Active')", (sid, cid))
    conn.commit()
    client.post("/admin/announcements", {"title": "Exam", "body": "Friday", "course_id": cid})
    assert conn.execute("SELECT COUNT(*) FROM notifications WHERE user_id = ?", (uid,)).fetchone()[0] == 1


def test_attendance(client, conn, helpers):
    _admin(client, conn, helpers)
    sid, _ = helpers["student"](conn)
    cid = helpers["course"](conn)
    eid = conn.execute("INSERT INTO enrollments (student_id, course_id, status) VALUES (?, ?, 'Active')",
                       (sid, cid)).lastrowid
    conn.commit()
    client.post(f"/admin/courses/{cid}/sessions", {"title": "Live 1", "starts_at": "2030-05-01T18:30"})
    lsid = conn.execute("SELECT id, starts_at FROM live_sessions").fetchone()
    assert lsid[1] == "2030-05-01 18:30"
    client.post(f"/admin/sessions/{lsid[0]}/attendance", {f"att_{eid}": "Late"})
    assert conn.execute("SELECT status FROM attendance").fetchone()[0] == "Late"


def test_api_token_access(client, conn, helpers):
    sid, uid = helpers["student"](conn)
    helpers["course"](conn, "API course")
    conn.execute("UPDATE users SET api_token_hash = ? WHERE id = ?", (cms.api.hash_token("cp_test"), uid))
    conn.commit()
    assert client.get("/api/v1/me").status_code == 401
    r = client.get("/api/v1/me", headers={"Authorization": "Bearer cp_test"})
    assert r.status_code == 200 and r.get_json()["username"] == "neha"
    courses = client.get("/api/v1/courses", headers={"Authorization": "Bearer cp_test"}).get_json()
    assert any(c["title"] == "API course" for c in courses["courses"])
    assert client.get("/api/v1/students", headers={"Authorization": "Bearer cp_test"}).status_code == 403


def test_lesson_video_and_notes_upload(client, conn, helpers):
    _admin(client, conn, helpers)
    cid = helpers["course"](conn)
    lid = conn.execute("SELECT id FROM lessons LIMIT 1").fetchone()[0]
    video = b"\x00\x00\x00\x18ftypmp42" + b"x" * 5000
    r = client.post(f"/admin/lessons/{lid}/edit", {
        "title": "Lesson 1", "content": "x", "duration_min": "5",
        "video_file": (io.BytesIO(video), "intro.mp4"), "notes_file": (io.BytesIO(b"%PDF-1.4 notes"), "week1.pdf"),
    }, content_type="multipart/form-data")
    assert r.status_code == 302
    vpath, vname, vsize, npath, nname = conn.execute(
        "SELECT video_path, video_name, video_size, notes_path, notes_name FROM lessons WHERE id = ?", (lid,)).fetchone()
    assert vname == "intro.mp4" and vsize == len(video) and nname == "week1.pdf"
    # streaming with HTTP range (seeking)
    part = client.get(f"/media/videos/{vpath}", headers={"Range": "bytes=0-99"})
    assert part.status_code == 206 and len(part.data) == 100 and part.mimetype == "video/mp4"
    assert client.get(f"/media/notes/{npath}").status_code == 200
    assert b"intro.mp4" in client.get("/admin/media-library?show=video").data
    # wrong type is rejected
    client.post(f"/admin/lessons/{lid}/media", {"video_file": (io.BytesIO(b"x"), "virus.exe")},
                content_type="multipart/form-data")
    assert conn.execute("SELECT video_path FROM lessons WHERE id = ?", (lid,)).fetchone()[0] == vpath
    # students who aren't enrolled can't stream it; enrolled students can
    client.logout()
    sid, _ = helpers["student"](conn)
    client.login("neha", "nehapass1")
    assert client.get(f"/media/videos/{vpath}").status_code == 403
    client.post(f"/portal/enroll/{cid}")
    assert client.get(f"/media/videos/{vpath}").status_code == 200
    page = client.get(f"/portal/course/{cid}/lesson/{lid}").data
    assert b"<video" in page and b"Lecture notes" in page and b"pdf-frame" in page


def test_removing_lesson_media_deletes_files(client, conn, helpers, tmp_path):
    _admin(client, conn, helpers)
    helpers["course"](conn)
    lid = conn.execute("SELECT id FROM lessons LIMIT 1").fetchone()[0]
    client.post(f"/admin/lessons/{lid}/media", {"video_file": (io.BytesIO(b"abc"), "a.webm")},
                content_type="multipart/form-data")
    vpath = conn.execute("SELECT video_path FROM lessons WHERE id = ?", (lid,)).fetchone()[0]
    stored = tmp_path / "uploads" / "videos" / vpath
    assert stored.exists()
    client.post(f"/admin/lessons/{lid}/edit", {"title": "L", "remove_video": "on"})
    assert conn.execute("SELECT video_path FROM lessons WHERE id = ?", (lid,)).fetchone()[0] is None
    assert not stored.exists()
