"""Operational features: health check, demo seed data, .env loading, proxy handling."""
import os

import pytest

import cms
import cms.db
from cms.env import load_dotenv
from cms.seed import DEMO_PASSWORD, seed_demo


def test_healthz(client):
    resp = client.get("/healthz")
    assert resp.status_code == 200
    assert resp.get_json() == {"status": "ok", "version": cms.__version__}


def test_seed_demo_populates_and_logs_in(app, client):
    conn = cms.db.get_connection()
    seed_demo(conn)
    assert conn.execute("SELECT COUNT(*) FROM courses").fetchone()[0] == 3
    assert conn.execute("SELECT COUNT(*) FROM enrollments WHERE certificate_code IS NOT NULL").fetchone()[0] == 2
    with pytest.raises(RuntimeError):
        seed_demo(conn)  # refuses to touch a non-empty database
    conn.close()

    resp = client.login("student", DEMO_PASSWORD)
    assert resp.status_code == 302
    assert client.get("/portal/").status_code == 200
    assert client.get("/catalog").status_code == 200
    assert client.get("/portal/calendar").status_code == 200
    client.logout()

    assert client.admin_login("admin", DEMO_PASSWORD).status_code == 302
    for url in ("/admin/", "/admin/courses", "/admin/students", "/admin/enrollments", "/admin/payments",
                "/admin/reports", "/admin/calendar"):
        assert client.get(url).status_code == 200, url


def test_load_dotenv_does_not_override(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text('# comment\nCP_TEST_A="quoted value"\nexport CP_TEST_B=2\nCP_TEST_C=from-file\n', encoding="utf-8")
    monkeypatch.setenv("CP_TEST_C", "from-env")
    for key in ("CP_TEST_A", "CP_TEST_B"):
        monkeypatch.delenv(key, raising=False)
    load_dotenv(str(env))
    assert os.environ["CP_TEST_A"] == "quoted value"
    assert os.environ["CP_TEST_B"] == "2"
    assert os.environ["CP_TEST_C"] == "from-env"
    for key in ("CP_TEST_A", "CP_TEST_B"):
        monkeypatch.delenv(key, raising=False)


def test_forwarded_for_ignored_without_trust_proxy(app, client):
    """A spoofed X-Forwarded-For must not change the IP recorded for failed logins."""
    client.post("/login", {"email": "nobody", "password": "wrong"}, headers={"X-Forwarded-For": "6.6.6.6"})
    conn = cms.db.get_connection()
    ips = [r[0] for r in conn.execute("SELECT ip FROM login_attempts")]
    conn.close()
    assert ips and "6.6.6.6" not in ips
