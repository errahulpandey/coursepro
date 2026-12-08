"""Shared fixtures: every test gets a fresh SQLite database and upload folder in a temp dir."""
import os
import sys

import pytest
from werkzeug.security import generate_password_hash

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("SECRET_KEY", "test-secret")

import cms  # noqa: E402
import cms.admin.system  # noqa: E402
import cms.db  # noqa: E402
import cms.uploads  # noqa: E402


@pytest.fixture()
def app(tmp_path, monkeypatch):
    db_path = str(tmp_path / "test.db")
    uploads = str(tmp_path / "uploads")
    monkeypatch.setattr(cms.db, "DB_PATH", db_path)
    monkeypatch.setattr(cms.admin.system, "DB_PATH", db_path)
    monkeypatch.setattr(cms.db, "UPLOAD_DIR", uploads)
    monkeypatch.setattr(cms.uploads, "UPLOAD_DIR", uploads)
    for var in ("SMTP_HOST", "STRIPE_SECRET_KEY"):
        monkeypatch.delenv(var, raising=False)
    application = cms.create_app()
    application.config.update(TESTING=True)
    yield application


@pytest.fixture()
def conn(app):
    c = cms.db.get_connection()
    c.row_factory = None  # plain tuples are easier to assert on
    yield c
    c.close()


class Client:
    """Test client wrapper that adds the session CSRF token to every POST."""

    def __init__(self, flask_client):
        self.c = flask_client

    def _token(self):
        with self.c.session_transaction() as s:
            s.setdefault("_csrf", "test-token")
            return s["_csrf"]

    def get(self, url, **kw):
        return self.c.get(url, **kw)

    def post(self, url, data=None, **kw):
        data = dict(data or {})
        data["_csrf"] = self._token()
        return self.c.post(url, data=data, **kw)

    def login(self, ident, password):
        return self.post("/login", {"email": ident, "password": password})

    def admin_login(self, ident, password):
        return self.post("/admin/login", {"email": ident, "password": password})

    def logout(self):
        return self.get("/logout")


@pytest.fixture()
def client(app):
    return Client(app.test_client())


def make_user(conn, username, role="admin", password="secret123", student_id=None, email=None):
    cur = conn.execute(
        "INSERT INTO users (username, email, password, full_name, role, student_id, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)",
        (username, email or f"{username}@example.com", generate_password_hash(password),
         username.title(), role, student_id))
    conn.commit()
    return cur.lastrowid


def make_student(conn, name="Neha Verma", email="neha@example.com", password="nehapass1"):
    sid = conn.execute("INSERT INTO students (name, email, phone, created_at) VALUES (?, ?, '—', CURRENT_TIMESTAMP)",
                       (name, email)).lastrowid
    conn.commit()
    uid = make_user(conn, name.split()[0].lower(), "student", password, sid, email)
    return sid, uid


def make_course(conn, title="Python 101", price=0, capacity=30, instructor_id=None, status="Active"):
    cid = conn.execute(
        "INSERT INTO courses (title, instructor, duration, capacity, price, status, category, level, description, "
        "instructor_id, created_at) VALUES (?, 'Ada', '4 weeks', ?, ?, ?, 'Programming', 'Beginner', 'Learn', ?, "
        "CURRENT_TIMESTAMP)", (title, capacity, price, status, instructor_id)).lastrowid
    mid = conn.execute("INSERT INTO modules (course_id, title, position) VALUES (?, 'Basics', 1)", (cid,)).lastrowid
    for i in range(2):
        conn.execute("INSERT INTO lessons (module_id, title, content, duration_min, position) VALUES (?, ?, ?, 10, ?)",
                     (mid, f"Lesson {i + 1}", "## Hello\n\nSome **bold** text", i + 1))
    conn.commit()
    return cid


@pytest.fixture()
def helpers():
    return {"user": make_user, "student": make_student, "course": make_course}
