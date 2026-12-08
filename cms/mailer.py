"""Email delivery via SMTP (background thread) with a database log.

When SMTP isn't configured, messages are only written to the email log, which admins
can read under Admin → Email. This keeps password-reset links usable during development.
"""
import os
import smtplib
import ssl
import threading
from email.message import EmailMessage

from .db import get_connection


def _config(settings):
    return {
        "host": os.environ.get("SMTP_HOST") or settings.get("smtp_host", ""),
        "port": int(os.environ.get("SMTP_PORT") or settings.get("smtp_port") or 587),
        "user": os.environ.get("SMTP_USER") or settings.get("smtp_user", ""),
        "password": os.environ.get("SMTP_PASSWORD") or settings.get("smtp_password", ""),
        "sender": os.environ.get("SMTP_FROM") or settings.get("smtp_from", "") or settings.get("support_email", ""),
        "tls": (os.environ.get("SMTP_TLS") or settings.get("smtp_tls", "1")) == "1",
        "site": settings.get("site_name", "CoursePro"),
    }


def smtp_configured(settings):
    return bool(_config(settings)["host"])


def _deliver(log_id, cfg, to, subject, body):
    status, error = "sent", None
    try:
        msg = EmailMessage()
        msg["From"] = f"{cfg['site']} <{cfg['sender']}>"
        msg["To"] = to
        msg["Subject"] = subject
        msg.set_content(body)
        if cfg["port"] == 465:
            server = smtplib.SMTP_SSL(cfg["host"], cfg["port"], context=ssl.create_default_context(), timeout=20)
        else:
            server = smtplib.SMTP(cfg["host"], cfg["port"], timeout=20)
            if cfg["tls"]:
                server.starttls(context=ssl.create_default_context())
        if cfg["user"]:
            server.login(cfg["user"], cfg["password"])
        server.send_message(msg)
        server.quit()
    except Exception as exc:  # noqa: BLE001 - record any delivery failure
        status, error = "failed", str(exc)[:500]
    conn = get_connection()
    conn.execute("UPDATE email_log SET status = ?, error = ? WHERE id = ?", (status, error, log_id))
    conn.commit()
    conn.close()


def send_email(conn, settings, to, subject, body, sync=False):
    """Queue an email. `conn` is the request's DB connection (caller commits)."""
    if not to:
        return
    cfg = _config(settings)
    configured = bool(cfg["host"])
    cur = conn.execute("INSERT INTO email_log (recipient, subject, body, status) VALUES (?, ?, ?, ?)",
                       (to, subject, body, "queued" if configured else "logged"))
    if configured:
        log_id = cur.lastrowid
        conn.commit()  # make the log row visible to the worker thread
        if sync:
            _deliver(log_id, cfg, to, subject, body)
        else:
            threading.Thread(target=_deliver, args=(log_id, cfg, to, subject, body), daemon=True).start()
