def _setup(conn, helpers, price=1000):
    sid, uid = helpers["student"](conn)
    cid = helpers["course"](conn, "Paid course", price=price)
    return sid, uid, cid


def test_paid_course_redirects_to_checkout(client, conn, helpers):
    sid, uid, cid = _setup(conn, helpers)
    client.login("neha", "nehapass1")
    r = client.post(f"/portal/enroll/{cid}")
    assert "/portal/checkout/" in r.headers["Location"]
    assert client.get(f"/portal/checkout/{cid}").status_code == 200


def test_demo_payment_with_coupon(client, conn, helpers):
    sid, uid, cid = _setup(conn, helpers)
    conn.execute("INSERT INTO coupons (code, kind, value) VALUES ('SAVE20', 'percent', 20)")
    conn.commit()
    client.login("neha", "nehapass1")
    r = client.post(f"/portal/checkout/{cid}", {"action": "pay", "method": "demo", "coupon": "save20"})
    assert r.status_code == 302
    p = conn.execute("SELECT id, amount, discount, status, provider FROM payments").fetchone()
    assert (p[1], p[2], p[3], p[4]) == (800, 200, "paid", "demo")
    e = conn.execute("SELECT payment_status, amount FROM enrollments WHERE student_id = ?", (sid,)).fetchone()
    assert e[0] == "Paid" and e[1] == 800
    assert conn.execute("SELECT used FROM coupons").fetchone()[0] == 1
    receipt = client.get(f"/receipt/{p[0]}")
    assert receipt.status_code == 200 and b"SAVE20" in receipt.data


def test_full_discount_enrolls_free(client, conn, helpers):
    sid, uid, cid = _setup(conn, helpers)
    conn.execute("INSERT INTO coupons (code, kind, value) VALUES ('FREE', 'percent', 100)")
    conn.commit()
    client.login("neha", "nehapass1")
    client.post(f"/portal/checkout/{cid}", {"action": "pay", "coupon": "FREE"})
    assert conn.execute("SELECT payment_status FROM enrollments").fetchone()[0] == "Free"


def test_invalid_and_expired_coupons(client, conn, helpers):
    sid, uid, cid = _setup(conn, helpers)
    conn.execute("INSERT INTO coupons (code, kind, value, expires_at) VALUES ('OLD', 'percent', 50, '2000-01-01')")
    conn.commit()
    client.login("neha", "nehapass1")
    assert b"expired" in client.get(f"/portal/checkout/{cid}?coupon=OLD").data
    client.post(f"/portal/checkout/{cid}", {"action": "pay", "method": "demo", "coupon": "NOPE"})
    assert conn.execute("SELECT COUNT(*) FROM payments").fetchone()[0] == 0


def test_offline_payment_then_admin_confirms(client, conn, helpers):
    sid, uid, cid = _setup(conn, helpers)
    helpers["user"](conn, "boss")
    client.login("neha", "nehapass1")
    client.post(f"/portal/checkout/{cid}", {"action": "pay", "method": "offline"})
    pid, status = conn.execute("SELECT id, status FROM payments").fetchone()
    assert status == "pending"
    client.logout()
    client.admin_login("boss", "secret123")
    client.post(f"/admin/payments/{pid}/mark-paid")
    assert conn.execute("SELECT status FROM payments").fetchone()[0] == "paid"
    assert conn.execute("SELECT payment_status FROM enrollments").fetchone()[0] == "Paid"
    client.post(f"/admin/payments/{pid}/refund")
    assert conn.execute("SELECT payment_status FROM enrollments").fetchone()[0] == "Refunded"


def test_receipt_is_private(client, conn, helpers):
    sid, uid, cid = _setup(conn, helpers)
    client.login("neha", "nehapass1")
    client.post(f"/portal/checkout/{cid}", {"action": "pay", "method": "demo"})
    pid = conn.execute("SELECT id FROM payments").fetchone()[0]
    client.logout()
    helpers["student"](conn, "Eve Spy", "eve@example.com", "evepass11")
    client.login("eve", "evepass11")
    assert client.get(f"/receipt/{pid}").status_code == 403


def test_admin_marking_enrollment_paid_records_payment(client, conn, helpers):
    sid, uid, cid = _setup(conn, helpers)
    helpers["user"](conn, "boss")
    client.admin_login("boss", "secret123")
    client.post("/admin/enrollments", {"student_id": sid, "course_id": cid})
    eid = conn.execute("SELECT id FROM enrollments").fetchone()[0]
    client.post(f"/admin/enrollments/{eid}/update", {"status": "Active", "payment_status": "Paid", "progress": "0"})
    assert conn.execute("SELECT provider, status FROM payments").fetchone() == ("manual", "paid")
