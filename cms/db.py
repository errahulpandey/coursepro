"""Database connection, schema and lightweight migrations."""
import os
import secrets
import sqlite3

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# Storage locations can be overridden with environment variables (useful for Docker volumes).
DB_PATH = os.environ.get("DATABASE_PATH") or os.path.join(BASE_DIR, "course_management.db")

DEFAULT_SETTINGS = {
    "site_name": "CoursePro",
    "tagline": "Learn new skills with expert-led courses",
    "currency": "₹",
    "allow_registration": "1",
    "support_email": "support@coursepro.local",
    "smtp_host": "",
    "smtp_port": "587",
    "smtp_user": "",
    "smtp_password": "",
    "smtp_from": "",
    "smtp_tls": "1",
    "email_notifications": "1",
    "stripe_secret_key": "",
    "demo_payments": "1",
    "offline_payments": "1",
    "theme": "sapphire",
    "color_mode": "dark",
}

UPLOAD_DIR = os.environ.get("UPLOAD_DIR") or os.path.join(BASE_DIR, "uploads")
INSTANCE_DIR = os.environ.get("INSTANCE_DIR") or os.path.join(BASE_DIR, "instance")


def get_connection():
    os.makedirs(os.path.dirname(os.path.abspath(DB_PATH)), exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def _add_column(cur, table, column, definition):
    """Add a column if missing. Returns True when the column was just created."""
    existing = [row[1] for row in cur.execute(f"PRAGMA table_info({table})")]
    if column not in existing:
        cur.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
        return True
    return False


def new_certificate_code():
    return "CP-" + secrets.token_hex(2).upper() + "-" + secrets.token_hex(2).upper()


def init_db():
    conn = get_connection()
    cur = conn.cursor()

    # ---- core tables (original schema) ----
    cur.executescript("""
    CREATE TABLE IF NOT EXISTS users (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        username TEXT NOT NULL UNIQUE,
        email TEXT NOT NULL UNIQUE,
        password TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS courses (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        title TEXT NOT NULL,
        instructor TEXT NOT NULL,
        duration TEXT NOT NULL,
        description TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS students (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        email TEXT NOT NULL UNIQUE,
        phone TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS enrollments (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        student_id INTEGER,
        course_id INTEGER,
        enrollment_date TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY(student_id) REFERENCES students(id),
        FOREIGN KEY(course_id) REFERENCES courses(id)
    );

    -- ---- new tables ----
    CREATE TABLE IF NOT EXISTS modules (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        course_id INTEGER NOT NULL REFERENCES courses(id) ON DELETE CASCADE,
        title TEXT NOT NULL,
        position INTEGER DEFAULT 0
    );
    CREATE TABLE IF NOT EXISTS lessons (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        module_id INTEGER NOT NULL REFERENCES modules(id) ON DELETE CASCADE,
        title TEXT NOT NULL,
        content TEXT DEFAULT '',
        video_url TEXT,
        duration_min INTEGER DEFAULT 0,
        is_preview INTEGER DEFAULT 0,
        position INTEGER DEFAULT 0
    );
    CREATE TABLE IF NOT EXISTS lesson_progress (
        enrollment_id INTEGER NOT NULL REFERENCES enrollments(id) ON DELETE CASCADE,
        lesson_id INTEGER NOT NULL REFERENCES lessons(id) ON DELETE CASCADE,
        completed_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (enrollment_id, lesson_id)
    );
    CREATE TABLE IF NOT EXISTS announcements (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        course_id INTEGER REFERENCES courses(id) ON DELETE CASCADE,
        title TEXT NOT NULL,
        body TEXT NOT NULL,
        author_id INTEGER,
        pinned INTEGER DEFAULT 0,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );
    CREATE TABLE IF NOT EXISTS reviews (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        course_id INTEGER NOT NULL REFERENCES courses(id) ON DELETE CASCADE,
        student_id INTEGER NOT NULL REFERENCES students(id) ON DELETE CASCADE,
        rating INTEGER NOT NULL CHECK (rating BETWEEN 1 AND 5),
        comment TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        UNIQUE (course_id, student_id)
    );
    CREATE TABLE IF NOT EXISTS activity_log (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER,
        username TEXT,
        action TEXT NOT NULL,
        details TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );
    CREATE TABLE IF NOT EXISTS settings (
        key TEXT PRIMARY KEY,
        value TEXT
    );

    -- ---- assessments ----
    CREATE TABLE IF NOT EXISTS quizzes (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        course_id INTEGER NOT NULL REFERENCES courses(id) ON DELETE CASCADE,
        title TEXT NOT NULL,
        description TEXT,
        pass_mark INTEGER DEFAULT 60,
        max_attempts INTEGER DEFAULT 0,
        position INTEGER DEFAULT 0,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );
    CREATE TABLE IF NOT EXISTS quiz_questions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        quiz_id INTEGER NOT NULL REFERENCES quizzes(id) ON DELETE CASCADE,
        text TEXT NOT NULL,
        options TEXT NOT NULL,
        correct INTEGER NOT NULL,
        points INTEGER DEFAULT 1,
        position INTEGER DEFAULT 0
    );
    CREATE TABLE IF NOT EXISTS quiz_attempts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        quiz_id INTEGER NOT NULL REFERENCES quizzes(id) ON DELETE CASCADE,
        enrollment_id INTEGER NOT NULL REFERENCES enrollments(id) ON DELETE CASCADE,
        score INTEGER, total INTEGER, percent INTEGER, passed INTEGER,
        answers TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );
    CREATE TABLE IF NOT EXISTS assignments (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        course_id INTEGER NOT NULL REFERENCES courses(id) ON DELETE CASCADE,
        title TEXT NOT NULL,
        instructions TEXT,
        due_date TEXT,
        max_points INTEGER DEFAULT 100,
        allow_file INTEGER DEFAULT 1,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );
    CREATE TABLE IF NOT EXISTS submissions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        assignment_id INTEGER NOT NULL REFERENCES assignments(id) ON DELETE CASCADE,
        enrollment_id INTEGER NOT NULL REFERENCES enrollments(id) ON DELETE CASCADE,
        body TEXT, file_path TEXT, file_name TEXT,
        submitted_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        score REAL, feedback TEXT, graded_at TIMESTAMP, graded_by INTEGER,
        UNIQUE (assignment_id, enrollment_id)
    );

    -- ---- content & engagement ----
    CREATE TABLE IF NOT EXISTS lesson_files (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        lesson_id INTEGER NOT NULL REFERENCES lessons(id) ON DELETE CASCADE,
        file_path TEXT NOT NULL, file_name TEXT NOT NULL, size INTEGER,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );
    CREATE TABLE IF NOT EXISTS questions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        lesson_id INTEGER NOT NULL REFERENCES lessons(id) ON DELETE CASCADE,
        parent_id INTEGER REFERENCES questions(id) ON DELETE CASCADE,
        user_id INTEGER,
        body TEXT NOT NULL,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );
    CREATE TABLE IF NOT EXISTS lesson_notes (
        enrollment_id INTEGER NOT NULL REFERENCES enrollments(id) ON DELETE CASCADE,
        lesson_id INTEGER NOT NULL REFERENCES lessons(id) ON DELETE CASCADE,
        body TEXT DEFAULT '',
        bookmarked INTEGER DEFAULT 0,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (enrollment_id, lesson_id)
    );
    CREATE TABLE IF NOT EXISTS live_sessions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        course_id INTEGER NOT NULL REFERENCES courses(id) ON DELETE CASCADE,
        title TEXT NOT NULL,
        starts_at TEXT NOT NULL,
        duration_min INTEGER DEFAULT 60,
        meeting_url TEXT,
        notes TEXT
    );
    CREATE TABLE IF NOT EXISTS attendance (
        session_id INTEGER NOT NULL REFERENCES live_sessions(id) ON DELETE CASCADE,
        enrollment_id INTEGER NOT NULL REFERENCES enrollments(id) ON DELETE CASCADE,
        status TEXT NOT NULL,
        PRIMARY KEY (session_id, enrollment_id)
    );
    CREATE TABLE IF NOT EXISTS waitlist (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        course_id INTEGER NOT NULL REFERENCES courses(id) ON DELETE CASCADE,
        student_id INTEGER NOT NULL REFERENCES students(id) ON DELETE CASCADE,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        UNIQUE (course_id, student_id)
    );

    -- ---- commerce ----
    CREATE TABLE IF NOT EXISTS coupons (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        code TEXT NOT NULL UNIQUE,
        kind TEXT DEFAULT 'percent',
        value REAL NOT NULL,
        max_uses INTEGER DEFAULT 0,
        used INTEGER DEFAULT 0,
        expires_at TEXT,
        course_id INTEGER REFERENCES courses(id) ON DELETE CASCADE,
        active INTEGER DEFAULT 1,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );
    CREATE TABLE IF NOT EXISTS payments (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        enrollment_id INTEGER,
        student_id INTEGER,
        course_id INTEGER,
        student_name TEXT,
        course_title TEXT,
        amount REAL DEFAULT 0,
        discount REAL DEFAULT 0,
        coupon_code TEXT,
        provider TEXT,
        reference TEXT,
        status TEXT DEFAULT 'pending',
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        paid_at TIMESTAMP
    );

    -- ---- system ----
    CREATE TABLE IF NOT EXISTS notifications (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        title TEXT NOT NULL,
        body TEXT,
        link TEXT,
        read_at TIMESTAMP,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );
    CREATE TABLE IF NOT EXISTS email_log (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        recipient TEXT, subject TEXT, body TEXT,
        status TEXT, error TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );
    CREATE TABLE IF NOT EXISTS login_attempts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ip TEXT, identifier TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );
    CREATE TABLE IF NOT EXISTS trash (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        entity TEXT NOT NULL,
        entity_id INTEGER,
        label TEXT,
        payload TEXT NOT NULL,
        deleted_by TEXT,
        deleted_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );
    """)

    # ---- migrations on existing tables ----
    _add_column(cur, "users", "created_at", "TIMESTAMP")
    if _add_column(cur, "users", "role", "TEXT DEFAULT 'student'"):
        # Accounts that existed before roles were introduced are administrators.
        cur.execute("UPDATE users SET role = 'admin'")
    _add_column(cur, "users", "full_name", "TEXT")
    _add_column(cur, "users", "is_active", "INTEGER DEFAULT 1")
    _add_column(cur, "users", "student_id", "INTEGER")
    _add_column(cur, "users", "last_login", "TIMESTAMP")

    _add_column(cur, "courses", "category", "TEXT DEFAULT 'General'")
    _add_column(cur, "courses", "level", "TEXT DEFAULT 'Beginner'")
    _add_column(cur, "courses", "capacity", "INTEGER DEFAULT 30")
    _add_column(cur, "courses", "price", "REAL DEFAULT 0")
    _add_column(cur, "courses", "status", "TEXT DEFAULT 'Active'")
    _add_column(cur, "courses", "created_at", "TIMESTAMP")
    _add_column(cur, "courses", "start_date", "TEXT")
    _add_column(cur, "courses", "end_date", "TEXT")
    _add_column(cur, "courses", "instructor_id", "INTEGER")
    _add_column(cur, "courses", "featured", "INTEGER DEFAULT 0")
    _add_column(cur, "courses", "outcomes", "TEXT")

    _add_column(cur, "students", "created_at", "TIMESTAMP")

    _add_column(cur, "enrollments", "status", "TEXT DEFAULT 'Active'")
    _add_column(cur, "enrollments", "progress", "INTEGER DEFAULT 0")
    _add_column(cur, "enrollments", "grade", "TEXT")
    if _add_column(cur, "enrollments", "payment_status", "TEXT DEFAULT 'Pending'"):
        # Treat historical enrollments as settled.
        cur.execute("""
            UPDATE enrollments SET payment_status = CASE
                WHEN (SELECT COALESCE(price, 0) FROM courses WHERE courses.id = course_id) > 0
                THEN 'Paid' ELSE 'Free' END
        """)
    if _add_column(cur, "enrollments", "amount", "REAL DEFAULT 0"):
        cur.execute("""
            UPDATE enrollments SET amount =
                (SELECT COALESCE(price, 0) FROM courses WHERE courses.id = course_id)
        """)
    _add_column(cur, "enrollments", "completed_at", "TIMESTAMP")
    _add_column(cur, "enrollments", "certificate_code", "TEXT")
    _add_column(cur, "enrollments", "score", "REAL")
    _add_column(cur, "enrollments", "grade_manual", "INTEGER DEFAULT 0")

    _add_column(cur, "courses", "cover_path", "TEXT")
    _add_column(cur, "courses", "prerequisite_id", "INTEGER")
    _add_column(cur, "lessons", "unlock_after_days", "INTEGER DEFAULT 0")
    for col, typ in (("video_path", "TEXT"), ("video_name", "TEXT"), ("video_size", "INTEGER"),
                     ("notes_path", "TEXT"), ("notes_name", "TEXT"), ("notes_size", "INTEGER")):
        _add_column(cur, "lessons", col, typ)
    _add_column(cur, "users", "avatar_path", "TEXT")
    _add_column(cur, "users", "api_token_hash", "TEXT")
    # Existing manually-entered grades are treated as manual overrides.
    cur.execute("UPDATE enrollments SET grade_manual = 1 WHERE grade IS NOT NULL AND grade != '' "
                "AND grade_manual = 0 AND score IS NULL")

    # ---- data clean-up / backfills ----
    for table in ("users", "courses", "students"):
        cur.execute(f"UPDATE {table} SET created_at = CURRENT_TIMESTAMP WHERE created_at IS NULL")

    cur.execute("""
        DELETE FROM enrollments
        WHERE student_id NOT IN (SELECT id FROM students)
           OR course_id NOT IN (SELECT id FROM courses)
    """)

    for row in cur.execute("SELECT id FROM enrollments WHERE status = 'Completed' "
                           "AND certificate_code IS NULL").fetchall():
        cur.execute("UPDATE enrollments SET certificate_code = ?, "
                    "completed_at = COALESCE(completed_at, CURRENT_TIMESTAMP) WHERE id = ?",
                    (new_certificate_code(), row[0]))

    for key, value in DEFAULT_SETTINGS.items():
        cur.execute("INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)", (key, value))

    cur.execute("CREATE INDEX IF NOT EXISTS idx_enr_student ON enrollments(student_id)")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_enr_course ON enrollments(course_id)")
    cur.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_cert ON enrollments(certificate_code)")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_notif_user ON notifications(user_id, read_at)")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_login_attempts ON login_attempts(identifier, created_at)")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_questions_lesson ON questions(lesson_id)")

    os.makedirs(UPLOAD_DIR, exist_ok=True)
    for sub in ("covers", "avatars", "lessons", "submissions", "videos", "notes"):
        os.makedirs(os.path.join(UPLOAD_DIR, sub), exist_ok=True)

    conn.commit()
    conn.close()
