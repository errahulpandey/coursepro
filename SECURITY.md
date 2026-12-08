# Security Policy

## Supported versions

Security fixes are applied to the latest release on the `main` branch.

## Reporting a vulnerability

**Please do not open a public issue for security problems.**

Use GitHub's private reporting: go to the repository's **Security** tab and choose **Report a vulnerability**. Include:

- a description of the issue and its impact
- steps to reproduce, or a proof of concept
- the version or commit you tested

You should get a response within a few days. Please give us reasonable time to release a fix before disclosing the issue publicly.

## Deployment checklist

- Set a long random `SECRET_KEY`, and never commit `.env` or `instance/secret_key`.
- Serve over HTTPS and set `SESSION_COOKIE_SECURE=1`.
- Set `TRUST_PROXY=1` **only** when a reverse proxy you control sets `X-Forwarded-For`. Otherwise clients could spoof their IP address.
- Never run `python app.py` (the Flask debug server) on a public network; use `serve.py` or Docker.
- Don't run `manage.py seed-demo` on a public site. Demo accounts have a published password.
- Back up the database regularly (`python manage.py backup`) and keep backups private, because they contain personal data.
