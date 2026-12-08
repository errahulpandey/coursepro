"""Command-line admin tools (run on the server, no login needed).

    python manage.py list-admins
    python manage.py reset-password admin@example.com   # username or email
    python manage.py create-admin
    python manage.py unlock                            # clear failed-login lockouts
    python manage.py seed-demo                         # fill a fresh database with demo data
    python manage.py backup [path]                     # consistent copy of the database
"""
import argparse
import getpass
import sqlite3
import sys
from datetime import datetime

from werkzeug.security import generate_password_hash

from cms.auth import password_valid
from cms import db as cms_db
from cms.db import get_connection, init_db
from cms.seed import DEMO_PASSWORD, seed_demo


def _ask_password():
    while True:
        pw = getpass.getpass("New password: ")
        err = password_valid(pw)
        if err:
            print(f"  {err}")
            continue
        if pw != getpass.getpass("Repeat password: "):
            print("  Passwords do not match.")
            continue
        return pw


def list_admins(conn, _args):
    rows = conn.execute("SELECT id, username, email, role, is_active FROM users "
                        "WHERE role IN ('admin', 'instructor') ORDER BY role, id").fetchall()
    if not rows:
        print("No admin or instructor accounts. Create one with: python manage.py create-admin")
    for r in rows:
        print(f"#{r['id']:<4} {r['role']:<11} {r['username']:<24} {r['email']}{'' if r['is_active'] else '  (inactive)'}")


def reset_password(conn, args):
    ident = args.user.lower()
    user = conn.execute("SELECT * FROM users WHERE lower(username) = ? OR lower(email) = ?", (ident, ident)).fetchone()
    if not user:
        sys.exit(f"No user found with username or email '{args.user}'.")
    print(f"Resetting password for {user['username']} ({user['role']}, {user['email']})")
    pw = args.password or _ask_password()
    if args.password and password_valid(pw):
        sys.exit(password_valid(pw))
    conn.execute("UPDATE users SET password = ?, is_active = 1 WHERE id = ?", (generate_password_hash(pw), user["id"]))
    conn.execute("DELETE FROM login_attempts WHERE identifier IN (?, ?)", (user["username"].lower(), user["email"].lower()))
    conn.commit()
    where = "/login" if user["role"] == "student" else "/admin/login"
    print(f"Done. Sign in at {where}")


def create_admin(conn, args):
    username = args.username or input("Username: ").strip()
    email = (args.email or input("Email: ").strip()).lower()
    full_name = args.name or input("Full name (optional): ").strip() or username
    pw = args.password or _ask_password()
    try:
        conn.execute("INSERT INTO users (username, email, password, full_name, role, is_active, created_at) "
                     "VALUES (?, ?, ?, ?, 'admin', 1, CURRENT_TIMESTAMP)",
                     (username, email, generate_password_hash(pw), full_name))
        conn.commit()
    except sqlite3.IntegrityError:
        sys.exit("That username or email is already taken. Use reset-password instead.")
    print(f"Admin '{username}' created. Sign in at http://127.0.0.1:5000/admin/login")


def unlock(conn, _args):
    n = conn.execute("DELETE FROM login_attempts").rowcount
    conn.commit()
    print(f"Cleared {n} failed login attempt(s).")


def seed(conn, _args):
    try:
        accounts = seed_demo(conn)
    except RuntimeError as exc:
        sys.exit(str(exc))
    print("Demo data created. All demo accounts use the password:", DEMO_PASSWORD)
    print(f"  Admin console  http://127.0.0.1:5000/admin/login  ->  {accounts['admin']} / {accounts['instructor']}")
    print(f"  Student portal http://127.0.0.1:5000/login        ->  {', '.join(accounts['students'])}")
    print("Change or remove these accounts before exposing the site to the internet.")


def backup(conn, args):
    path = args.path or f"coursepro_backup_{datetime.now():%Y%m%d_%H%M%S}.db"
    dst = sqlite3.connect(path)
    with dst:
        conn.backup(dst)
    dst.close()
    print(f"Backed up {cms_db.DB_PATH} -> {path}")


def main():
    parser = argparse.ArgumentParser(description="CoursePro admin tools")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list-admins", help="show admin and instructor accounts")
    p = sub.add_parser("reset-password", help="set a new password for any account")
    p.add_argument("user", help="username or email")
    p.add_argument("--password", help="(optional) new password; prompted securely if omitted")
    p = sub.add_parser("create-admin", help="create a new administrator account")
    p.add_argument("--username")
    p.add_argument("--email")
    p.add_argument("--name")
    p.add_argument("--password")
    sub.add_parser("unlock", help="clear login lockouts")
    sub.add_parser("seed-demo", help="populate an empty database with demo courses and accounts")
    p = sub.add_parser("backup", help="write a consistent snapshot of the database")
    p.add_argument("path", nargs="?", help="output file (default: coursepro_backup_<timestamp>.db)")
    args = parser.parse_args()

    init_db()
    conn = get_connection()
    {"list-admins": list_admins, "reset-password": reset_password,
     "create-admin": create_admin, "unlock": unlock, "seed-demo": seed, "backup": backup}[args.cmd](conn, args)
    conn.close()


if __name__ == "__main__":
    main()
