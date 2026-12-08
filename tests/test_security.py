import re


def test_security_headers(client):
    r = client.get("/")
    assert r.status_code == 200
    assert r.headers["X-Content-Type-Options"] == "nosniff"
    assert r.headers["X-Frame-Options"] == "SAMEORIGIN"


def test_csrf_required(client, conn, helpers):
    helpers["user"](conn, "boss")
    r = client.c.post("/admin/login", data={"email": "boss", "password": "secret123"})
    assert r.status_code == 302
    with client.c.session_transaction() as s:
        assert "user_id" not in s


def test_login_and_role_redirect(client, conn, helpers):
    helpers["user"](conn, "boss")
    r = client.admin_login("boss", "secret123")
    assert r.status_code == 302 and "/admin" in r.headers["Location"]
    assert client.get("/admin/").status_code == 200


def test_login_lockout_after_five_failures(client, conn, helpers):
    helpers["user"](conn, "boss")
    for _ in range(5):
        client.admin_login("boss", "wrong")
    client.admin_login("boss", "secret123")  # correct password, but locked
    with client.c.session_transaction() as s:
        assert "user_id" not in s


def test_register_enforces_password_policy(client):
    data = {"full_name": "Sam Lee", "username": "sam", "email": "sam@example.com", "phone": "1",
            "password": "short", "confirm_password": "short", "terms": "on"}
    r = client.post("/register", data)
    assert r.status_code == 200 and b"8 characters" in r.data
    data.update(password="longenough", confirm_password="longenough")
    assert b"letters and numbers" in client.post("/register", data).data
    data.update(password="goodpass1", confirm_password="goodpass1")
    assert client.post("/register", data).status_code == 302


def test_forgot_and_reset_password(client, conn, helpers):
    helpers["user"](conn, "boss")
    client.post("/forgot-password", {"email": "boss@example.com"})
    body = conn.execute("SELECT body FROM email_log ORDER BY id DESC LIMIT 1").fetchone()[0]
    token = re.search(r"/reset-password/(\S+)", body).group(1)
    r = client.post(f"/reset-password/{token}", {"password": "brandnew9", "confirm_password": "brandnew9"})
    assert r.status_code == 302
    assert client.admin_login("boss", "brandnew9").status_code == 302
    client.logout()
    # links are single-use
    r = client.get(f"/reset-password/{token}")
    assert r.status_code == 302 and "forgot-password" in r.headers["Location"]


def test_forgot_password_does_not_reveal_accounts(client, conn):
    r = client.post("/forgot-password", {"email": "nobody@example.com"})
    assert r.status_code == 302
    assert conn.execute("SELECT COUNT(*) FROM email_log").fetchone()[0] == 0


def test_student_cannot_open_admin(client, conn, helpers):
    helpers["student"](conn)
    client.login("neha", "nehapass1")
    assert client.get("/admin/").status_code in (302, 403)


def test_instructor_scoped_to_own_courses(client, conn, helpers):
    uid = helpers["user"](conn, "teach", "instructor")
    mine = helpers["course"](conn, "Mine", instructor_id=uid)
    other = helpers["course"](conn, "Other")
    client.admin_login("teach", "secret123")
    assert client.get(f"/admin/courses/{mine}").status_code == 200
    assert client.get(f"/admin/courses/{other}").status_code == 403
    listing = client.get("/admin/courses").data
    assert b"Mine" in listing and b"Other" not in listing
    assert client.get("/admin/settings").status_code in (302, 403)


def _signed_in(client):
    with client.c.session_transaction() as s:
        return "user_id" in s


def test_admin_login_page_is_separate(client):
    page = client.get("/admin/login")
    assert page.status_code == 200 and b"Admin login" in page.data and b"Staff only" in page.data
    assert b"Student login" in client.get("/login").data


def test_staff_cannot_use_student_login(client, conn, helpers):
    helpers["user"](conn, "boss")
    r = client.login("boss", "secret123")
    assert "/admin/login" in r.headers["Location"] and not _signed_in(client)


def test_student_cannot_use_admin_login(client, conn, helpers):
    helpers["student"](conn)
    r = client.admin_login("neha", "nehapass1")
    assert r.headers["Location"].endswith("/login") and not _signed_in(client)
    assert client.login("neha", "nehapass1").headers["Location"].endswith("/portal/")


def test_admin_pages_redirect_to_admin_login(client):
    r = client.get("/admin/courses")
    assert r.status_code == 302 and "/admin/login" in r.headers["Location"]
    r = client.get("/portal/")
    assert r.status_code == 302 and "/admin/login" not in r.headers["Location"]


def test_admin_login_is_logged_and_logout_returns_to_admin_login(client, conn, helpers):
    helpers["user"](conn, "boss")
    client.admin_login("boss", "secret123")
    assert conn.execute("SELECT COUNT(*) FROM activity_log WHERE action = 'signed in to admin console'").fetchone()[0] == 1
    assert "/admin/login" in client.logout().headers["Location"]
