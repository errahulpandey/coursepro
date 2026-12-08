"""Demo data for trying CoursePro locally:  python manage.py seed-demo

Creates an admin, an instructor, a handful of students and three courses with modules,
lessons, a quiz, an assignment, a live session, reviews, a coupon and enrollments.
Every demo account uses the password printed at the end of the command.
"""
import json
from datetime import datetime, timedelta

from werkzeug.security import generate_password_hash

from .db import new_certificate_code

DEMO_PASSWORD = "demo1234"

COURSES = [
    {
        "title": "Python for Beginners",
        "category": "Programming", "level": "Beginner", "duration": "6 weeks", "price": 0, "featured": 1,
        "description": "Learn Python from scratch: variables, control flow, functions and files.",
        "outcomes": "Write and run Python scripts\nUse lists, dicts and loops\nRead and write files",
        "modules": [
            ("Getting started", [("Installing Python", 8, 1), ("Your first program", 12, 1)]),
            ("Core language", [("Variables and types", 15, 0), ("Conditionals and loops", 20, 0),
                               ("Functions", 18, 0)]),
            ("Working with data", [("Lists and dictionaries", 22, 0), ("Reading files", 16, 0)]),
        ],
        "quiz": ("Python basics check", [
            ("Which keyword defines a function?", ["func", "def", "lambda", "fn"], 1),
            ("What does len([1, 2, 3]) return?", ["2", "3", "4", "Error"], 1),
            ("Which type is immutable?", ["list", "dict", "tuple", "set"], 2),
        ]),
    },
    {
        "title": "Data Analysis with Pandas",
        "category": "Data Science", "level": "Intermediate", "duration": "8 weeks", "price": 1499, "featured": 1,
        "description": "Clean, transform and visualise real-world datasets with pandas and matplotlib.",
        "outcomes": "Load CSV and Excel data\nGroup, pivot and merge tables\nPlot trends",
        "modules": [
            ("DataFrames", [("Series and DataFrames", 20, 1), ("Selecting data", 25, 0)]),
            ("Transformations", [("Grouping and aggregation", 30, 0), ("Merging datasets", 25, 0)]),
        ],
        "quiz": ("Pandas fundamentals", [
            ("Which method shows the first rows?", ["top()", "head()", "first()", "start()"], 1),
            ("Which method groups rows?", ["group()", "cluster()", "groupby()", "split()"], 2),
        ]),
    },
    {
        "title": "UI Design Fundamentals",
        "category": "Design", "level": "Beginner", "duration": "4 weeks", "price": 999, "featured": 0,
        "description": "Layout, typography, colour and accessibility for clean, usable interfaces.",
        "outcomes": "Apply spacing and grid systems\nChoose accessible colour palettes",
        "modules": [
            ("Foundations", [("Visual hierarchy", 14, 1), ("Typography", 18, 0), ("Colour", 16, 0)]),
        ],
        "quiz": None,
    },
]

STUDENTS = [
    ("Aarav Sharma", "aarav@example.com"), ("Maya Patel", "maya@example.com"),
    ("Leo Fernandes", "leo@example.com"), ("Sara Khan", "sara@example.com"),
    ("Noah Williams", "noah@example.com"), ("Isha Verma", "isha@example.com"),
]


def _user(conn, username, email, full_name, role, student_id=None):
    return conn.execute(
        "INSERT INTO users (username, email, password, full_name, role, is_active, student_id, created_at) "
        "VALUES (?, ?, ?, ?, ?, 1, ?, CURRENT_TIMESTAMP)",
        (username, email, generate_password_hash(DEMO_PASSWORD), full_name, role, student_id)).lastrowid


def seed_demo(conn):
    """Insert demo content. Refuses to run on a database that already has courses or users."""
    if conn.execute("SELECT COUNT(*) FROM courses").fetchone()[0] or \
            conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]:
        raise RuntimeError("The database already has data. Seed demo data only into a fresh database "
                           "(delete course_management.db or point DATABASE_PATH at a new file).")

    admin_id = _user(conn, "admin", "admin@example.com", "Demo Admin", "admin")
    instructor_id = _user(conn, "instructor", "instructor@example.com", "Priya Nair", "instructor")

    student_ids = []
    for i, (name, email) in enumerate(STUDENTS):
        sid = conn.execute("INSERT INTO students (name, email, phone, created_at) VALUES (?, ?, ?, CURRENT_TIMESTAMP)",
                           (name, email, f"+91 90000 0000{i}")).lastrowid
        student_ids.append(sid)
        # The first two students get portal logins: student / student2
        if i < 2:
            _user(conn, "student" if i == 0 else "student2", email, name, "student", sid)

    today = datetime.now().date()
    course_ids = []
    for ci, c in enumerate(COURSES):
        cid = conn.execute(
            "INSERT INTO courses (title, instructor, duration, description, category, level, capacity, price, "
            "status, created_at, start_date, instructor_id, featured, outcomes) "
            "VALUES (?, 'Priya Nair', ?, ?, ?, ?, 30, ?, 'Active', CURRENT_TIMESTAMP, ?, ?, ?, ?)",
            (c["title"], c["duration"], c["description"], c["category"], c["level"], c["price"],
             (today + timedelta(days=7 * ci)).isoformat(), instructor_id, c["featured"], c["outcomes"])).lastrowid
        course_ids.append(cid)
        for mpos, (mtitle, lessons) in enumerate(c["modules"]):
            mid = conn.execute("INSERT INTO modules (course_id, title, position) VALUES (?, ?, ?)",
                               (cid, mtitle, mpos)).lastrowid
            for lpos, (ltitle, minutes, preview) in enumerate(lessons):
                conn.execute(
                    "INSERT INTO lessons (module_id, title, content, duration_min, is_preview, position) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (mid, ltitle, f"## {ltitle}\n\nLesson notes for **{ltitle}**. Replace this with your own "
                                  "content: Markdown is supported.", minutes, preview, lpos))
        if c["quiz"]:
            qtitle, questions = c["quiz"]
            qid = conn.execute("INSERT INTO quizzes (course_id, title, description, pass_mark) VALUES (?, ?, ?, 60)",
                               (cid, qtitle, "A short check of the key ideas.")).lastrowid
            for pos, (text, options, correct) in enumerate(questions):
                conn.execute("INSERT INTO quiz_questions (quiz_id, text, options, correct, position) "
                             "VALUES (?, ?, ?, ?, ?)", (qid, text, json.dumps(options), correct, pos))
        conn.execute("INSERT INTO assignments (course_id, title, instructions, due_date, max_points) "
                     "VALUES (?, ?, ?, ?, 100)",
                     (cid, f"{c['title']}: mini project", "Submit a short project applying what you learned.",
                      (today + timedelta(days=21)).isoformat()))
        conn.execute("INSERT INTO live_sessions (course_id, title, starts_at, duration_min, meeting_url) "
                     "VALUES (?, ?, ?, 60, 'https://meet.example.com/demo')",
                     (cid, f"{c['title']}: live Q&A",
                      (datetime.now() + timedelta(days=2 + ci)).replace(hour=18, minute=0).strftime("%Y-%m-%d %H:%M")))

    conn.execute("INSERT INTO announcements (course_id, title, body, author_id, pinned) VALUES (NULL, ?, ?, ?, 1)",
                 ("Welcome to CoursePro!", "This is demo data. Explore the admin console and the student portal.",
                  admin_id))
    conn.execute("INSERT INTO coupons (code, kind, value, max_uses) VALUES ('WELCOME20', 'percent', 20, 100)")

    # Enrollments with varied progress; one completed with a certificate.
    plan = [(0, 0, 100), (0, 1, 40), (1, 0, 60), (1, 2, 0), (2, 0, 20), (3, 1, 80), (4, 2, 100), (5, 0, 0)]
    for s_idx, c_idx, pct in plan:
        cid, price = course_ids[c_idx], COURSES[c_idx]["price"]
        done = pct == 100
        eid = conn.execute(
            "INSERT INTO enrollments (student_id, course_id, status, progress, payment_status, amount, "
            "completed_at, certificate_code) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (student_ids[s_idx], cid, "Completed" if done else "Active", pct, "Paid" if price else "Free", price,
             datetime.now().strftime("%Y-%m-%d %H:%M:%S") if done else None,
             new_certificate_code() if done else None)).lastrowid
        lesson_ids = [r[0] for r in conn.execute(
            "SELECT l.id FROM lessons l JOIN modules m ON m.id = l.module_id WHERE m.course_id = ? "
            "ORDER BY m.position, l.position", (cid,))]
        for lid in lesson_ids[:round(len(lesson_ids) * pct / 100)]:
            conn.execute("INSERT INTO lesson_progress (enrollment_id, lesson_id) VALUES (?, ?)", (eid, lid))
        if price:
            conn.execute("INSERT INTO payments (enrollment_id, student_id, course_id, student_name, course_title, "
                         "amount, provider, status, paid_at) VALUES (?, ?, ?, ?, ?, ?, 'demo', 'paid', CURRENT_TIMESTAMP)",
                         (eid, student_ids[s_idx], cid, STUDENTS[s_idx][0], COURSES[c_idx]["title"], price))
        if pct >= 60:
            conn.execute("INSERT OR IGNORE INTO reviews (course_id, student_id, rating, comment) VALUES (?, ?, ?, ?)",
                         (cid, student_ids[s_idx], 5 if done else 4, "Clear explanations and useful exercises."))
    conn.commit()
    return {"admin": "admin", "instructor": "instructor", "students": ["student", "student2"]}
