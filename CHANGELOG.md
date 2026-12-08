# Changelog

All notable changes to this project are documented here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses [Semantic Versioning](https://semver.org/).

## [1.0.0] - 2026-12-08

First open-source release.

### Added
- Courses, modules and lessons with video and notes uploads, drip release and prerequisites
- Quizzes, assignments, grading, live sessions, attendance and calendar
- Student portal with progress, notes, bookmarks, Q&A, reviews and certificates
- Coupons, Stripe Checkout, offline and demo payments, receipts
- Admin, instructor and student roles; reports; CSV import and export; activity log; trash
- JSON API with personal access tokens
- `/healthz` health check endpoint
- `manage.py seed-demo` and `manage.py backup` commands
- Configuration through environment variables or a `.env` file (`DATABASE_PATH`, `UPLOAD_DIR`, `INSTANCE_DIR`, `TRUST_PROXY`)
- Dockerfile, docker-compose and GitHub Actions CI

### Fixed
- The admin and student calendars no longer crash when a month contains a course start date
- `X-Forwarded-For` is now ignored unless `TRUST_PROXY=1`, so clients can no longer spoof their IP to get around the login lockout
- Removed deprecated `datetime.utcnow()` calls
