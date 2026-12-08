# Contributing to CoursePro

Thanks for helping out! Bug reports, fixes, docs and features are all welcome.

## Getting set up

```bash
git clone https://github.com/errahulpandey/coursepro.git
cd coursepro
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
python manage.py seed-demo
python app.py
```

## Before you open a pull request

1. **Open an issue first** for larger changes so we can agree on the approach.
2. **Add or update tests** in `tests/`. Each test gets a fresh temporary database (see `tests/conftest.py`).
3. Run the checks:
   ```bash
   python -m pytest
   ruff check .
   ```
4. Keep pull requests focused: one fix or feature per PR.

## Conventions

- **No new runtime dependencies** without discussion. The app intentionally needs only Flask and Waitress.
- **Database changes** go in `cms/db.py`: add tables with `CREATE TABLE IF NOT EXISTS` and columns with `_add_column(...)`, so existing installs migrate automatically on startup. Never drop or rename columns.
- **SQL** must use `?` placeholders for values. Never format user input into SQL.
- **Forms** that POST must include the CSRF token (`{{ csrf_token() }}`; see existing templates).
- **Access control:** staff views use the admin blueprint guard; instructor queries must be limited with `scope_sql(...)` so instructors only see their own courses.
- **Front end:** plain CSS and JavaScript in `static/`, with no build step.
- Line length is 120 characters.

## Commit messages

Write a short summary in the imperative mood ("Add waitlist email", not "Added..."), with details in the body if needed.

## Code of conduct

By participating you agree to follow the [Code of Conduct](CODE_OF_CONDUCT.md).
