# CoursePro

A self-hosted course management platform for schools, training teams and independent instructors. Run courses, lessons, quizzes, assignments, live sessions, payments and certificates from one small Python app with **no external services required**.

Built with Flask and SQLite, so you can run it on a laptop, a small VPS or in Docker.

[![CI](https://github.com/errahulpandey/coursepro/actions/workflows/ci.yml/badge.svg)](https://github.com/errahulpandey/coursepro/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.10%2B-blue)
![License: MIT](https://img.shields.io/badge/license-MIT-green)

## Features

**Teaching**
- Courses with modules and lessons (Markdown content, video and notes uploads, downloadable files)
- Free preview lessons, drip release (unlock after N days) and course prerequisites
- Quizzes with automatic grading, pass marks and attempt limits
- Assignments with file submissions, grading and feedback
- Live sessions with meeting links, attendance tracking and a shared calendar
- Announcements, per-lesson Q&A, course reviews and ratings

**Students**
- Student portal with progress tracking, notes and bookmarks, and search
- Certificates of completion with public verification (`/verify/<code>`)
- Waitlists when a course is full
- In-app notifications and email notifications

**Administration**
- Roles: **admin**, **instructor** (sees only their own courses) and **student**
- Dashboard, enrollment trends and revenue reports
- CSV import of students; CSV exports
- Coupons; payments through Stripe Checkout, offline/manual payments or a demo mode; receipts
- Email over SMTP, with an email log when SMTP isn't configured
- Activity log, trash with restore, media library, one-click database backup
- 11 colour themes with light and dark mode

**Platform**
- Read-only JSON API with personal access tokens (`/api/v1`)
- CSRF protection, login lockout after repeated failures, hashed passwords and API tokens, security headers
- Health check endpoint (`/healthz`) for Docker and uptime monitors

## Quick start

Requires Python 3.10 or newer.

```bash
git clone https://github.com/errahulpandey/coursepro.git
cd coursepro
python -m venv .venv
# Windows: .venv\Scripts\activate     macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt

python manage.py seed-demo   # optional: sample courses, students and demo accounts
python app.py                # http://127.0.0.1:5000
```

**Without demo data,** open <http://127.0.0.1:5000/register>. The **first account you register becomes the administrator.**

**With demo data,** every account uses the password `demo1234`:

| Where | Username |
|---|---|
| Admin console: `/admin/login` | `admin`, `instructor` |
| Student portal: `/login` | `student`, `student2` |

> Demo accounts have a public password. Don't use `seed-demo` on a site that is reachable from the internet.

## Running in production

### Docker

```bash
cp .env.example .env    # set SECRET_KEY, and SESSION_COOKIE_SECURE=1 if served over HTTPS
docker compose up -d    # http://localhost:8000
```

The database, uploads and the generated secret key are kept in the `coursepro-data` volume. Run admin commands inside the container:

```bash
docker compose exec coursepro python manage.py create-admin
docker compose exec coursepro python manage.py backup /data/backup.db
```

### Waitress (Windows or Linux, no Docker)

```bash
pip install -r requirements.txt
export SECRET_KEY="$(python -c 'import secrets; print(secrets.token_hex(32))')"
python serve.py --port 8000
```

Put a reverse proxy (nginx, Caddy) with HTTPS in front of it, then set `TRUST_PROXY=1` and `SESSION_COOKIE_SECURE=1`.

## Configuration

Settings come from environment variables or a `.env` file in the project root (see [.env.example](.env.example)). Real environment variables take precedence over the file. Branding, currency, registration, themes, SMTP and payment options can also be changed in **Admin → Settings**.

| Variable | Default | Purpose |
|---|---|---|
| `SECRET_KEY` | generated in `instance/secret_key` | Signs sessions and password-reset links |
| `SESSION_COOKIE_SECURE` | `0` | Set to `1` when served over HTTPS |
| `TRUST_PROXY` | `0` | Set to `1` behind a reverse proxy so client IPs and HTTPS are detected correctly |
| `FLASK_DEBUG` | `1` (with `app.py` only) | Flask debugger for the development server |
| `DATABASE_PATH` | `./course_management.db` | SQLite database file |
| `UPLOAD_DIR` | `./uploads` | Uploaded videos, notes, covers and submissions |
| `INSTANCE_DIR` | `./instance` | Generated secret key |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_FROM`, `SMTP_TLS` | unset | Outgoing email |
| `STRIPE_SECRET_KEY` | unset | Enables Stripe Checkout |

## Admin command line

```bash
python manage.py list-admins
python manage.py create-admin
python manage.py reset-password <username-or-email>
python manage.py unlock               # clear login lockouts
python manage.py seed-demo            # demo data (empty database only)
python manage.py backup [file.db]     # consistent snapshot of the database
```

## API

Create a token under **My account → API access**, then:

```bash
curl -H "Authorization: Bearer <token>" http://127.0.0.1:5000/api/v1/me/enrollments
```

| Endpoint | Access |
|---|---|
| `GET /api/v1/courses`, `GET /api/v1/courses/<id>` | token |
| `GET /api/v1/me`, `GET /api/v1/me/enrollments` | token |
| `GET /api/v1/students`, `GET /api/v1/enrollments` | admin and instructor tokens |

## Project layout

```
cms/            application package
  admin/        admin console blueprints (courses, students, assessments, commerce, ...)
  portal.py     student portal
  public.py     landing page, catalog, certificates, receipts
  auth.py       login, registration, password reset, account
  api.py        JSON API
  db.py         schema and in-place migrations
templates/      Jinja templates
static/         CSS and JavaScript (no build step)
tests/          pytest suite
app.py          development server
serve.py        production server (Waitress)
manage.py       admin command line
```

The schema is created and migrated automatically on startup, and existing databases are upgraded in place.

## Development

```bash
pip install -r requirements-dev.txt
python -m pytest
ruff check .
```

See [CONTRIBUTING.md](CONTRIBUTING.md) for guidelines.

## Security

Please report vulnerabilities privately as described in [SECURITY.md](SECURITY.md).

## License

[MIT](LICENSE)
