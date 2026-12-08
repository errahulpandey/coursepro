"""CoursePro: course management platform (Flask application factory)."""
import os
import secrets
from datetime import timedelta

from .env import load_dotenv

load_dotenv()  # must run before .db reads DATABASE_PATH / UPLOAD_DIR / INSTANCE_DIR

from flask import Flask, jsonify, render_template  # noqa: E402

from .db import BASE_DIR, INSTANCE_DIR, get_connection, init_db  # noqa: E402
from .utils import check_csrf, close_db, register_template_helpers  # noqa: E402

__version__ = "1.0.0"


def _secret_key():
    """Use SECRET_KEY from the environment, else a random key persisted in instance/secret_key."""
    if os.environ.get("SECRET_KEY"):
        return os.environ["SECRET_KEY"]
    os.makedirs(INSTANCE_DIR, exist_ok=True)
    path = os.path.join(INSTANCE_DIR, "secret_key")
    if not os.path.exists(path):
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(secrets.token_hex(32))
    with open(path, encoding="utf-8") as fh:
        return fh.read().strip()


def create_app():
    app = Flask(__name__,
                template_folder=os.path.join(BASE_DIR, "templates"),
                static_folder=os.path.join(BASE_DIR, "static"))
    app.config.update(
        SECRET_KEY=_secret_key(),
        PERMANENT_SESSION_LIFETIME=timedelta(days=30),
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=os.environ.get("SESSION_COOKIE_SECURE") == "1",  # set to 1 behind HTTPS
        MAX_CONTENT_LENGTH=600 * 1024 * 1024,  # request cap; per-type limits are enforced in uploads.save_upload
    )

    if os.environ.get("TRUST_PROXY") == "1":
        # Behind nginx/Caddy/a load balancer: trust one hop of X-Forwarded-For/-Proto/-Host.
        from werkzeug.middleware.proxy_fix import ProxyFix
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

    init_db()

    app.teardown_appcontext(close_db)
    app.before_request(check_csrf)
    register_template_helpers(app)

    from .public import bp as public_bp
    from .auth import bp as auth_bp
    from .admin import bp as admin_bp
    from .portal import bp as portal_bp
    from .uploads import bp as media_bp
    from .api import bp as api_bp
    for bp in (public_bp, auth_bp, admin_bp, portal_bp, media_bp, api_bp):
        app.register_blueprint(bp)

    @app.route("/healthz")
    def healthz():
        """Liveness/readiness probe for Docker, Kubernetes and uptime monitors."""
        try:
            conn = get_connection()
            conn.execute("SELECT 1")
            conn.close()
        except Exception:  # noqa: BLE001
            return jsonify(status="error", database="unavailable"), 503
        return jsonify(status="ok", version=__version__)

    @app.after_request
    def security_headers(resp):
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        resp.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        return resp

    def error(code, title, message):
        return render_template("errors/error.html", code=code, title=title, message=message), code

    app.register_error_handler(403, lambda e: error(403, "Access denied", "You don't have permission to view this page."))
    app.register_error_handler(404, lambda e: error(404, "Page not found", "The page you're looking for doesn't exist or was removed."))
    app.register_error_handler(413, lambda e: error(413, "File too large", "Videos are limited to 500 MB and other files to 20 MB."))
    app.register_error_handler(500, lambda e: error(500, "Something went wrong", "An unexpected error occurred. Please try again."))

    return app
