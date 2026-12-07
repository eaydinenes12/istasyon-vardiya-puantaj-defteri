import http.client
import json
from pathlib import Path
import re
import secrets
import tempfile
import threading
from datetime import date, timedelta
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

import access
import access_services
import mobile_service
import operations
import open_shifts
import scheduling
from storage import Store


class MobileServiceTests(unittest.TestCase):
    month = "2026-10"
    day = "2026-10-12"
    password = "Test-Only-Vardiya-613!"

    def setUp(self):
        data = tempfile.TemporaryDirectory()
        self.addCleanup(data.cleanup)
        self.path = Path(data.name) / "test.sqlite3"
        self.token = secrets.token_urlsafe(32)
        with Store(self.path) as store:
            worker, colleague = store.add_people(["Mobil Deneme", "Başka Personel"])
            self.employee_id = worker["id"]
            entries = scheduling.normalize_schedule_entries(self.month, [
                {"row_id": "mobile-first", "employee_id": worker["id"], "section": "MARKET",
                 "days": {self.day: {"kind": "work", "start": "08:00", "end": "16:00"}}},
                {"row_id": "mobile-second", "employee_id": colleague["id"], "section": "MARKET",
                 "days": {self.day: {"kind": "work", "start": "17:00", "end": "24:00"}}},
            ], store.people())
            self.revision = store.save_schedule_month(self.month, entries, "")
            operations.publish_in_transaction(store, self.month, self.revision)
            store.save_user("test-admin", self.password, "admin")
            store.save_user("test-viewer", self.password, "viewer")
            now = access_services._now()
            with store.connection:
                store.connection.execute("INSERT INTO portal_tokens VALUES (?,?,?,?,?)",
                    (access_services._token_hash(self.token), worker["id"], now + 3600, None, now))
        stub_tls = SimpleNamespace(wrap_socket=lambda request, **kwargs: request)
        self.server = mobile_service.MobileServer(("127.0.0.1", 0), self.path, "", stub_tls)
        self.port = self.server.server_port
        self.server.origin = f"https://127.0.0.1:{self.port}"
        worker = threading.Thread(target=self.server.serve_forever, daemon=True)
        worker.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def exchange(self, path, data=None, cookie="", origin=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        headers = {"Cookie": cookie}
        try:
            if data is not None:
                headers.update({"Origin": self.server.origin if origin is None else origin,
                                "Content-Type": "application/x-www-form-urlencoded"})
            conn.request("GET" if data is None else "POST", path,
                         None if data is None else urlencode(data), headers)
            reply = conn.getresponse()
            return reply.status, reply.read().decode("utf-8"), reply.getheader("Set-Cookie", "")
        finally:
            conn.close()

    def login(self, route, fields):
        status, page, header = self.exchange(route, fields)
        self.assertEqual(status, 200, page)
        for attribute in ("Secure", "HttpOnly", "SameSite=Strict"):
            self.assertIn(attribute, header)
        return page, header.split(";")[0], re.search(r'name="csrf" value="([^"]+)', page)[1]

    def test_browser_manager_login_sends_same_origin_without_manual_headers(self):
        import ipaddress
        import ssl
        from datetime import datetime, timezone
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        from cryptography.x509.oid import NameOID
        from playwright.sync_api import TimeoutError as PlaywrightTimeoutError, sync_playwright

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
            name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")])
            now = datetime.now(timezone.utc).replace(tzinfo=None)
            cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
                    .public_key(key.public_key()).serial_number(x509.random_serial_number())
                    .not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=1))
                    .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]),
                                   critical=False).sign(key, hashes.SHA256()))
            cert_path, key_path = root / "cert.pem", root / "key.pem"
            cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
            key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                   serialization.NoEncryption()))
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(cert_path, key_path)
            service = mobile_service.MobileServer(("127.0.0.1", 0), self.path, "", context, manager_only=True)
            service.origin = f"https://127.0.0.1:{service.server_port}"
            threading.Thread(target=service.serve_forever, daemon=True).start()
            try:
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch(channel="msedge", headless=True)
                    try:
                        browser_context = browser.new_context(ignore_https_errors=True)
                        page = browser_context.new_page()
                        response = page.goto(service.origin + "/?mode=tablet&client=manager")
                        self.assertEqual(response.headers["referrer-policy"], "same-origin")
                        page.locator('input[name="username"]').fill("test-admin")
                        page.locator('input[name="password"]').fill(self.password)
                        with page.expect_response(lambda reply: "/admin-login?" in reply.url) as received:
                            page.locator('form[action^="/admin-login"] button').click()
                        reply = received.value
                        self.assertEqual(reply.request.all_headers().get("origin"), service.origin)
                        self.assertEqual(reply.status, 200)
                        self.assertIn("Vardiya Yönetici", page.title())
                        self.assertTrue(any(cookie["name"] for cookie in browser_context.cookies()
                                            if cookie["secure"] and cookie["httpOnly"]))
                        try:
                            with page.expect_response(lambda reply: reply.url == service.origin + "/session",
                                                      timeout=8000) as checked:
                                pass
                        except PlaywrightTimeoutError:
                            alert = page.get_by_role("alert").all_inner_texts()
                            self.fail(f"Oturum kontrolü yanıtı gelmedi; uyarı: {alert}")
                        self.assertEqual(checked.value.status, 204)
                        self.assertEqual(page.locator("main").count(), 1)
                        policy = reply.headers["content-security-policy"]
                        self.assertIn("connect-src 'self'", policy.split("; "))
                        cross_origin = []
                        page.route("https://outside.invalid/**", lambda route: (cross_origin.append(True), route.abort()))
                        self.assertFalse(page.evaluate("""async () => {
                          try { await fetch("https://outside.invalid/session"); return true; }
                          catch { return false; }
                        }"""))
                        self.assertFalse(cross_origin)
                        with service.guard:
                            service.sessions.clear()
                        with page.expect_response(lambda response: response.url == service.origin + "/session",
                                                  timeout=8000) as revoked:
                            pass
                        self.assertEqual(revoked.value.status, 401)
                        page.get_by_role("alert").wait_for(timeout=3000)
                        self.assertIn("Yeniden giriş yapın", page.get_by_role("alert").inner_text())
                        self.assertEqual(page.locator("main").count(), 0)
                        page.goto(service.origin + "/?mode=tablet&client=manager")
                        page.locator('input[name="username"]').fill("test-admin")
                        page.locator('input[name="password"]').fill(self.password)
                        page.locator('form[action^="/admin-login"] button').click()
                        page.route("**/session", lambda route: route.abort())
                        page.get_by_role("alert").wait_for(timeout=8000)
                        self.assertIn("Güvenli bağlantı doğrulanamadı", page.get_by_role("alert").inner_text())
                        self.assertEqual(page.locator("main").count(), 0)
                    finally:
                        browser.close()
            finally:
                service.shutdown()
                service.server_close()
        for origin in ("null", "https://other.invalid"):
            self.assertEqual(self.exchange("/admin-login", {"username": "test-admin", "password": self.password},
                                           origin=origin)[0], 403)

    def test_manager_login_does_not_inherit_changed_account(self):
        _, old_cookie, _ = self.login("/admin-login", {"username": "test-admin", "password": self.password})
        original = Store.authenticate_with_guard

        def changed_after_authentication(store, username, password):
            user, guard = original(store, username, password)
            store.save_user(username, "Test-New-Password!", "admin")
            return user, guard

        with patch.object(Store, "authenticate_with_guard", changed_after_authentication):
            status, _, header = self.exchange("/admin-login", {"username": "test-admin", "password": self.password})
        self.assertEqual(status, 400)
        self.assertNotIn("Max-Age=1800", header)
        self.assertEqual(self.exchange("/session", cookie=old_cookie)[0], 401)
        _, new_cookie, _ = self.login("/admin-login", {"username": "test-admin", "password": "Test-New-Password!"})
        self.assertEqual(self.exchange("/session", cookie=new_cookie)[0], 204)

    def test_mobile_request_history_is_atomic_and_omits_private_text(self):
        _, employee, csrf = self.login("/employee-login", {"code": self.token})
        fields = {"csrf": csrf, "kind": "leave", "start_date": self.day, "end_date": self.day,
                  "details": "Özel sentetik açıklama"}
        with patch.object(Store, "record_change", side_effect=ValueError("sentetik geçmiş hatası")):
            status, _, _ = self.exchange("/request", fields, employee)
        self.assertEqual(status, 400)
        with Store(self.path) as store:
            self.assertEqual(store.connection.execute("SELECT COUNT(*) FROM portal_requests").fetchone()[0], 0)
        self.assertEqual(self.exchange("/request", fields, employee)[0], 200)
        with Store(self.path) as store:
            history = store.change_history(action="access.portal.submit")
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]["actor"], f"Personel portalı #{self.employee_id}")
        self.assertEqual(history[0]["details"]["status"], "pending")
        self.assertNotIn(fields["details"], str(history))
        self.assertNotIn(self.token, str(history))

    def test_mobile_open_shift_volunteer_and_manager_assignment(self):
        day = (date.today() + timedelta(days=10)).isoformat()
        _, admin, admin_csrf = self.login("/admin-login?client=manager",
                                          {"username": "test-admin", "password": self.password})
        status, page, _ = self.exchange("/open-shift-create?client=manager", {
            "csrf": admin_csrf, "date": day, "section": "MARKET", "start": "09:00", "end": "17:00",
        }, admin)
        self.assertEqual(status, 200, page)
        with Store(self.path) as store:
            offer = open_shifts.manager_offers(store, day[:7])[0]
            revision = store.schedule_month(day[:7])["revision"]
        page, employee, employee_csrf = self.login("/employee-login", {"code": self.token})
        self.assertIn("Açık vardiyalar", page)
        self.assertIn(day, page)
        fields = {"csrf": employee_csrf, "id": offer["id"], "decision": "volunteer"}
        self.assertEqual(self.exchange("/open-shift-response", {**fields, "csrf": "bad"}, employee)[0], 403)
        self.assertEqual(self.exchange("/open-shift-response", fields, employee, origin="https://other.invalid")[0], 403)
        status, page, _ = self.exchange("/open-shift-response", fields, employee)
        self.assertEqual(status, 200, page)
        self.assertIn("yönetici kararını bekliyor", page)
        status, page, _ = self.exchange("/?client=manager&day=" + day, cookie=admin)
        self.assertEqual(status, 200, page)
        self.assertIn("Mobil Deneme", page)
        with Store(self.path) as store:
            person = open_shifts.manager_offers(store, day[:7])[0]["applicants"][0]
        decision = {"csrf": admin_csrf, "id": offer["id"], "employee_id": str(self.employee_id),
                    "revision": revision, "advisories": json.dumps(person["advisories"]), "confirm": "yes"}
        self.assertEqual(self.exchange("/open-shift-approve?client=manager", decision, employee)[0], 403)
        status, page, _ = self.exchange("/open-shift-approve?client=manager", decision, admin)
        self.assertEqual(status, 200, page)
        self.assertIn("planı ayrıca yayımlayın", page)
        with Store(self.path) as store:
            rows = store.schedule_month(day[:7])["entries"]
            self.assertEqual(next(row for row in rows if row["employee_id"] == self.employee_id)["days"][day]["start"], "09:00")
            self.assertFalse(store._setting("published_plans", {}).get(day[:7]))

    def test_mobile_request_requires_backup_and_rechecks_link(self):
        _, employee, csrf = self.login("/employee-login", {"code": self.token})
        fields = {"csrf": csrf, "kind": "leave", "start_date": self.day, "end_date": self.day, "details": "Deneme"}
        with patch.object(Store, "_backup_before_change", side_effect=OSError("sentetik disk hatası")):
            with self.assertLogs("access_services", level="ERROR"):
                status, page, _ = self.exchange("/request", fields, employee)
        self.assertEqual(status, 400)
        self.assertIn("Günlük yedek alınamadı", page)

        def revoke(store):
            store.connection.execute("UPDATE portal_tokens SET revoked_at=? WHERE token_hash=?",
                                     (access_services._now(), access_services._token_hash(self.token)))
            store.connection.commit()

        with patch.object(Store, "_backup_before_change", revoke):
            status, _, _ = self.exchange("/request", fields, employee)
        self.assertEqual(status, 400)
        with Store(self.path) as store:
            self.assertEqual(store.connection.execute("SELECT COUNT(*) FROM portal_requests").fetchone()[0], 0)

    def test_mobile_open_shift_requires_backup_and_rechecks_link(self):
        day = (date.today() + timedelta(days=10)).isoformat()
        with Store(self.path) as store:
            offer = open_shifts.create(store, {"date": day, "section": "MARKET", "start": "09:00", "end": "17:00"})
        _, employee, csrf = self.login("/employee-login", {"code": self.token})
        fields = {"csrf": csrf, "id": offer["id"], "decision": "volunteer"}
        with patch.object(Store, "_backup_before_change", side_effect=OSError("sentetik disk hatası")):
            with self.assertLogs("access_services", level="ERROR"):
                status, page, _ = self.exchange("/open-shift-response", fields, employee)
        self.assertEqual(status, 400)
        self.assertIn("Günlük yedek alınamadı", page)
        self.assertNotIn("sentetik disk hatası", page)

        def revoke(store):
            store.connection.execute("UPDATE portal_tokens SET revoked_at=? WHERE token_hash=?",
                                     (access_services._now(), access_services._token_hash(self.token)))
            store.connection.commit()

        with patch.object(Store, "_backup_before_change", revoke):
            status, _, _ = self.exchange("/open-shift-response", fields, employee)
        self.assertEqual(status, 400)
        with Store(self.path) as store:
            self.assertEqual(open_shifts.manager_offers(store, day[:7])[0]["applicants"], [])

    def test_mobile_open_shift_create_rechecks_manager_guard_inside_transaction(self):
        _, cookie, csrf = self.login("/admin-login", {"username": "test-admin", "password": self.password})
        original = open_shifts.create

        def changed_before_create(store, fields, authorize=None):
            store.save_user("test-admin", "Test-New-Password!", "admin")
            return original(store, fields, authorize)

        day = (date.today() + timedelta(days=10)).isoformat()
        with patch.object(open_shifts, "create", changed_before_create):
            status, _, _ = self.exchange("/open-shift-create", {
                "csrf": csrf, "date": day, "section": "MARKET", "start": "09:00", "end": "17:00",
            }, cookie)
        self.assertEqual(status, 400)
        with Store(self.path) as store:
            self.assertEqual(open_shifts.manager_offers(store, day[:7]), [])

    def test_manager_write_rechecks_account_after_session_lookup(self):
        _, cookie, csrf = self.login("/admin-login", {"username": "test-admin", "password": self.password})
        original = mobile_service._edit_day

        def changed_before_write(store, fields, authorize):
            store.save_user("test-admin", "Test-New-Password!", "admin")
            return original(store, fields, authorize)

        fields = {"csrf": csrf, "day": self.day, "row_id": "mobile-first",
                  "revision": self.revision, "start": "09:00", "end": "16:00"}
        with patch.object(mobile_service, "_edit_day", changed_before_write):
            self.assertEqual(self.exchange("/edit", fields, cookie)[0], 400)
        with Store(self.path) as store:
            row = store.schedule_month(self.month)["entries"][0]
            self.assertEqual(row["days"][self.day]["start"], "08:00")
        self.assertEqual(self.exchange("/session", cookie=cookie)[0], 401)

    def test_employee_only_sees_own_publication_and_revocation_applies_to_session(self):
        self.assertEqual(self.exchange("/api/people")[0], 404)
        page, cookie, csrf = self.login("/employee-login?mode=phone", {"code": self.token})
        self.assertIn('body class="phone"', page)
        self.assertIn('script nonce=', page)
        self.assertIn("08:00–16:00", page)
        self.assertNotIn("17:00–24:00", page)
        self.assertNotIn("Başka Personel", page)
        self.assertEqual(self.exchange("/session", cookie=cookie)[0], 204)
        self.assertEqual(self.exchange("/request", {"csrf": csrf}, cookie, origin="https://other.invalid")[0], 403)
        self.assertEqual(self.exchange("/edit", {"csrf": csrf}, cookie)[0], 400)
        data = {"csrf": csrf, "kind": "leave", "start_date": self.day, "end_date": self.day, "details": "Deneme"}
        self.assertEqual(self.exchange("/request", data, cookie)[0], 200)
        with Store(self.path) as store, store.connection:
            row = store.connection.execute("SELECT employee_id FROM portal_requests").fetchone()
            self.assertEqual(row[0], self.employee_id)
            store.connection.execute("UPDATE portal_tokens SET revoked_at=1")
        self.assertEqual(self.exchange("/session", cookie=cookie)[0], 401)
        self.assertEqual(self.exchange("/request", data, cookie)[0], 403)
        self.assertNotIn("08:00–16:00", self.exchange("/", cookie=cookie)[1])

    def test_employee_period_review_requires_session_csrf_and_shows_only_own_record(self):
        import attendance_period_reviews as reviews
        from server import ScheduleRequestHandler
        handler = object.__new__(ScheduleRequestHandler)
        with Store(self.path) as store:
            store.connection.execute("BEGIN IMMEDIATE")
            with store.connection:
                preview = reviews.preview(handler, store, self.month)
                item = reviews.publish(handler, store, {"month": self.month, "fingerprint": preview["fingerprint"]})
        page, cookie, csrf = self.login("/employee-login?mode=phone", {"code": self.token})
        self.assertIn("Dönemlik puantaj incelemem", page)
        self.assertNotIn("Başka Personel", page)
        data = {"csrf": csrf, "id": item["id"], "kind": "object", "reason": "Puantaj hatalı"}
        self.assertEqual(self.exchange("/period-review", {**data, "csrf": "bad"}, cookie)[0], 403)
        with patch.object(Store, "_backup_before_change", side_effect=OSError("sentetik disk hatası")):
            with self.assertLogs("access_services", level="ERROR"):
                status, page, _ = self.exchange("/period-review", data, cookie)
        self.assertEqual(status, 400)
        self.assertIn("Günlük yedek alınamadı", page)
        with Store(self.path) as store:
            self.assertIsNone(reviews.employee_publications(store, self.employee_id)[0]["person"]["response"])
        status, page, _ = self.exchange("/period-review", data, cookie)
        self.assertEqual(status, 200, page)
        self.assertIn("Puantaj yanıtınız kaydedildi", page)
        self.assertIn("Puantaj hatalı", page)
        self.assertEqual(self.exchange("/period-review", data, cookie)[0], 400)
        with Store(self.path) as store:
            records = reviews.publications(store)
            self.assertEqual(records[0]["people"][0]["response"]["reason"], "Puantaj hatalı")
            self.assertIsNone(records[0]["people"][1]["response"])

    def test_manager_can_decide_period_response_without_changing_attendance(self):
        import attendance_period_reviews as reviews
        from server import ScheduleRequestHandler
        handler = object.__new__(ScheduleRequestHandler)
        with Store(self.path) as store:
            store.connection.execute("BEGIN IMMEDIATE")
            with store.connection:
                preview = reviews.preview(handler, store, self.month)
                item = reviews.publish(handler, store, {"month": self.month, "fingerprint": preview["fingerprint"]})
                reviews.respond(handler, store, self.employee_id,
                                {"id": item["id"], "kind": "object", "reason": "<hatalı>"})
            previous = store.attendance_month(self.month)
        _, employee, employee_csrf = self.login("/employee-login", {"code": self.token})
        _, admin, admin_csrf = self.login("/admin-login?client=manager",
                                           {"username": "test-admin", "password": self.password})
        page = self.exchange("/?client=manager", cookie=admin)[1]
        self.assertIn("Puantaj teyidi yanıtları", page)
        self.assertIn("&lt;hatalı&gt;", page)
        self.assertNotIn("<hatalı>", page)
        data = {"csrf": admin_csrf, "id": item["id"], "employee_id": str(self.employee_id),
                "kind": "accepted", "note": "🟢" * 500}
        self.assertEqual(self.exchange("/period-decision", {**data, "csrf": employee_csrf}, employee)[0], 400)
        self.assertEqual(self.exchange("/period-decision", data, admin, origin="https://other.invalid")[0], 403)
        self.assertEqual(self.exchange("/period-decision", {**data, "csrf": "bad"}, admin)[0], 403)
        self.assertEqual(self.exchange("/period-decision", {**data, "employee_id": "invalid"}, admin)[0], 400)
        with patch.object(Store, "_backup_before_change", side_effect=OSError("sentetik disk hatası")):
            with self.assertLogs("access_services", level="ERROR"):
                status, page, _ = self.exchange("/period-decision", data, admin)
        self.assertEqual(status, 400)
        self.assertIn("Günlük yedek alınamadı", page)
        with Store(self.path) as store:
            self.assertIsNone(reviews.publications(store)[0]["people"][0]["decision"])

        def change_account(store):
            store.save_user("test-admin", "Test-New-Password!", "admin")

        with patch.object(Store, "_backup_before_change", change_account):
            status, _, _ = self.exchange("/period-decision", data, admin)
        self.assertEqual(status, 400)
        with Store(self.path) as store:
            self.assertIsNone(reviews.publications(store)[0]["people"][0]["decision"])
            store.save_user("test-admin", self.password, "admin")
        _, admin, admin_csrf = self.login("/admin-login?client=manager",
                                           {"username": "test-admin", "password": self.password})
        data["csrf"] = admin_csrf
        status, page, _ = self.exchange("/period-decision?client=manager", data, admin)
        self.assertEqual(status, 200, page)
        self.assertIn("puantaj değiştirilmedi", page)
        self.assertEqual(self.exchange("/period-decision", data, admin)[0], 400)
        with Store(self.path) as store:
            self.assertEqual(store.attendance_month(self.month), previous)
            decision = reviews.publications(store)[0]["people"][0]["decision"]
            self.assertEqual((decision["kind"], decision["note"], decision["actor"]),
                             ("accepted", data["note"], "test-admin"))

    def test_mobile_period_review_excludes_unsafe_decisions(self):
        people = [{"id": number, "name": f"Sentetik {number}", "response": {"kind": "confirm", "reason": ""},
                   "decision": None, "planned_hours": 8, "overtime_hours": 0}
                  for number in (2**53 - 1, 2**53, 2**53 + 1)]
        publications = [{"id": "a" * 32, "month": self.month, "people": people}]
        with Store(self.path) as store, patch("attendance_period_reviews.publications", return_value=publications):
            page = mobile_service._manager(store, "phone", "csrf", self.day)
        self.assertIn(f'name="employee_id" value="{2**53 - 1}"', page)
        self.assertNotIn(f'name="employee_id" value="{2**53}"', page)
        self.assertNotIn(f'name="employee_id" value="{2**53 + 1}"', page)
        self.assertEqual(page.count("Personel kimliği güvenle okunamadığı için karar verilemez."), 2)

    def test_mobile_manager_discloses_pending_review_limit(self):
        from unittest.mock import patch
        people = [{"id": number, "name": f"Personel {number}", "response": {"kind": "confirm", "reason": ""},
                   "decision": None, "planned_hours": 8, "overtime_hours": 0} for number in range(1, 52)]
        publications = [{"id": "a" * 32, "month": self.month, "people": people}]
        with Store(self.path) as store, patch("attendance_period_reviews.publications", return_value=publications):
            page = mobile_service._manager(store, "phone", "csrf", self.day)
        self.assertIn("Bekleyen 51 yanıttan ilk 50 tanesi", page)
        self.assertIn("Personel 50", page)
        self.assertNotIn("Personel 51", page)

    def test_preference_request_is_visible_to_manager_without_changing_schedule(self):
        page, cookie, csrf = self.login("/employee-login?mode=phone", {"code": self.token})
        self.assertIn('value="preference"', page)
        self.assertIn("zorunlu uygunluk veya izin değildir", page)
        self.assertIn("availability_0_start", page)
        data = {"csrf": csrf, "kind": "preference", "start_date": self.day,
                "end_date": self.day, "details": "Sabahı tercih ederim"}
        status, page, _ = self.exchange("/request", data, cookie)
        self.assertEqual(status, 200, page)
        self.assertIn("Vardiya tercihi", page)
        _, admin, admin_csrf = self.login("/admin-login?mode=phone",
                                           {"username": "test-admin", "password": self.password})
        status, manager_page, _ = self.exchange(f"/?mode=phone&day={self.day}", cookie=admin)
        self.assertEqual(status, 200)
        self.assertIn("Vardiya tercihi", manager_page)
        with Store(self.path) as store:
            row = store.connection.execute("SELECT id FROM portal_requests WHERE kind='preference'").fetchone()
        decision = {"csrf": admin_csrf, "id": row["id"], "decision": "accepted"}
        with patch.object(Store, "_backup_before_change", side_effect=OSError("sentetik disk hatası")):
            with self.assertLogs("access_services", level="ERROR"):
                status, page, _ = self.exchange("/review", decision, admin)
        self.assertEqual(status, 400)
        self.assertIn("Günlük yedek alınamadı", page)

        def change_account(store):
            store.save_user("test-admin", "Test-New-Password!", "admin")

        with patch.object(Store, "_backup_before_change", change_account):
            self.assertEqual(self.exchange("/review", decision, admin)[0], 400)
        with Store(self.path) as store:
            self.assertEqual(store.connection.execute("SELECT status FROM portal_requests WHERE id=?",
                                                       (row["id"],)).fetchone()[0], "pending")
            store.save_user("test-admin", self.password, "admin")
        _, admin, admin_csrf = self.login("/admin-login?mode=phone",
                                           {"username": "test-admin", "password": self.password})
        status, _, _ = self.exchange("/review", {"csrf": admin_csrf, "id": row["id"],
                                                  "decision": "accepted"}, admin)
        self.assertEqual(status, 200)
        with Store(self.path) as store:
            self.assertEqual(store.schedule_month(self.month)["revision"], self.revision)
            self.assertEqual(store.connection.execute("SELECT status FROM portal_requests WHERE id=?",
                                                       (row["id"],)).fetchone()[0], "accepted")
            details = json.loads(store.connection.execute(
                "SELECT details FROM change_history WHERE action='access.portal.review' ORDER BY id DESC"
            ).fetchone()[0])
            self.assertEqual(details["request_id"], str(row["id"]))
            self.assertEqual((details["previous_status"], details["status"]), ("pending", "accepted"))
        availability = {
            "csrf": csrf, "kind": "availability", "start_date": "2026-10-05",
            "end_date": "2026-10-11", "details": "",
            **{f"availability_{day}_{edge}": "" for day in range(7) for edge in ("start", "end")},
            "availability_0_start": "08:00", "availability_0_end": "12:00",
        }
        status, page, _ = self.exchange("/request", availability, cookie)
        self.assertEqual(status, 200, page)
        status, manager_page, _ = self.exchange(f"/?mode=phone&day={self.day}", cookie=admin)
        self.assertEqual(status, 200)
        self.assertIn("Çalışamayacağım saatler: Pazartesi 08:00–12:00", manager_page)
        with Store(self.path) as store:
            self.assertEqual(store.schedule_month(self.month)["revision"], self.revision)
            self.assertEqual(store.connection.execute(
                "SELECT status FROM portal_requests WHERE kind='availability'"
            ).fetchone()[0], "pending")

    def test_mobile_late_preference_is_not_added_to_frozen_collection(self):
        from datetime import datetime, timezone
        from unittest.mock import patch

        page, cookie, csrf = self.login("/employee-login?mode=phone", {"code": self.token})
        _, admin, _ = self.login("/admin-login?mode=phone",
                                 {"username": "test-admin", "password": self.password})
        opened = int(datetime(2026, 1, 1, 9, tzinfo=timezone.utc).timestamp())
        deadline = int(datetime(2026, 1, 3, 9, tzinfo=timezone.utc).timestamp())
        data = {"csrf": csrf, "kind": "preference", "start_date": "2026-01-05",
                "end_date": "2026-01-05", "details": "Sabah"}
        with patch.object(access_services, "_now", return_value=opened):
            with Store(self.path) as store, store.connection:
                access_services.open_preference_window(store, {
                    "week": "2026-01-05", "deadline": "2026-01-03T09:00:00+00:00"})
            self.assertIn("toplama açık", self.exchange("/", cookie=cookie)[1])
            self.assertEqual(self.exchange("/request", data, cookie)[0], 200)
        with patch.object(access_services, "_now", return_value=deadline):
            status, page, _ = self.exchange("/request", {**data, "details": "Geç değişiklik"}, cookie)
            self.assertEqual(status, 200, page)
            self.assertIn("değişiklik talebiniz yönetici incelemesine", page)
            self.assertIn("Son tarih sonrası değişiklik talebi", self.exchange("/", cookie=admin)[1])
            with Store(self.path) as store:
                window = access_services.preference_window_data(store)[0]
                self.assertEqual([row["details"] for row in window["submissions"]], ["Sabah"])

    def test_device_sessions_are_per_login_and_revocation_is_isolated(self):
        _, first_cookie, _ = self.login("/employee-login?mode=phone", {"code": self.token})
        _, second_cookie, _ = self.login("/employee-login?mode=phone", {"code": self.token})
        self.assertNotEqual(first_cookie, second_cookie)
        admin = SimpleNamespace(
            current_user={"username": "test-admin"},
            _store=lambda: Store(self.path),
            result=None,
            _json=lambda value, status=200: setattr(admin, "result", (status, value)),
        )
        self.assertTrue(access_services.handle_get(admin, "/api/access/device-sessions", {}))
        sessions = admin.result[1]["sessions"]
        active = [session for session in sessions if session["active"]]
        self.assertEqual(len(active), 2)
        self.assertEqual(len({session["session_id"] for session in active}), 2)
        with Store(self.path) as store:
            revoked_id = store.connection.execute(
                "SELECT session_id FROM portal_device_sessions WHERE session_hash=?",
                (access_services._token_hash(first_cookie.split("=", 1)[1]),),
            ).fetchone()["session_id"]
            user = next(item for item in store.users() if item["username"] == "test-admin")
            record = next(item for item in store._user_records() if item["username"] == "test-admin")
        revoke = SimpleNamespace(
            current_user=user,
            server=SimpleNamespace(sessions={"session": {**user, "_account_guard": access.account_guard(record)}}),
            _session_token=lambda: "session",
            _is_internal=lambda: False,
            _read_json=lambda maximum: {"session_id": revoked_id},
            _store=lambda: Store(self.path),
            _json=lambda value, status=200: setattr(revoke, "result", (status, value)),
            result=None,
        )
        self.assertTrue(access_services.handle_write(revoke, "POST", "/api/access/device-sessions/revoke"))
        self.assertEqual(self.exchange("/session", cookie=first_cookie)[0], 401)
        self.assertEqual(self.exchange("/session", cookie=second_cookie)[0], 204)
        self.assertTrue(access_services.handle_get(admin, "/api/access/device-sessions", {}))
        refreshed = admin.result[1]["sessions"]
        self.assertFalse(next(item for item in refreshed if item["session_id"] == revoked_id)["active"])
        self.assertTrue(next(item for item in refreshed if item["session_id"] != revoked_id)["active"])

    def test_employee_can_only_revoke_other_device_sessions_from_own_account(self):
        first_page, first_cookie, first_csrf = self.login(
            "/employee-login?mode=phone", {"code": self.token})
        _, second_cookie, _ = self.login("/employee-login?mode=phone", {"code": self.token})
        with Store(self.path) as store:
            now = access_services._now()
            other_person = next(person for person in store.people() if person["id"] != self.employee_id)
            other_token = secrets.token_urlsafe(32)
            with store.connection:
                store.connection.execute(
                    "INSERT INTO portal_tokens VALUES (?,?,?,?,?)",
                    (access_services._token_hash(other_token), other_person["id"], now + 3600, None, now),
                )
            first_id = store.connection.execute(
                "SELECT session_id FROM portal_device_sessions WHERE session_hash=?",
                (access_services._token_hash(first_cookie.split("=", 1)[1]),),
            ).fetchone()["session_id"]
            second_id = store.connection.execute(
                "SELECT session_id FROM portal_device_sessions WHERE session_hash=?",
                (access_services._token_hash(second_cookie.split("=", 1)[1]),),
            ).fetchone()["session_id"]
        _, other_cookie, _ = self.login("/employee-login?mode=phone", {"code": other_token})
        with Store(self.path) as store:
            other_id = store.connection.execute(
                "SELECT session_id FROM portal_device_sessions WHERE employee_id=?",
                (other_person["id"],),
            ).fetchone()["session_id"]

        first_page = self.exchange("/", cookie=first_cookie)[1]
        self.assertIn("Cihaz oturumlarım", first_page)
        self.assertNotIn(first_id, first_page)
        self.assertIn(second_id, first_page)
        self.assertNotIn(other_id, first_page)
        self.assertEqual(self.exchange("/device-session-revoke", {
            "csrf": "invalid", "session_id": second_id,
        }, first_cookie)[0], 403)
        self.assertEqual(self.exchange("/device-session-revoke", {
            "csrf": first_csrf, "session_id": first_id,
        }, first_cookie)[0], 400)
        self.assertEqual(self.exchange("/device-session-revoke", {
            "csrf": first_csrf, "session_id": other_id,
        }, first_cookie)[0], 400)
        self.assertEqual(self.exchange("/session", cookie=other_cookie)[0], 204)

        status, page, _ = self.exchange("/device-session-revoke", {
            "csrf": first_csrf, "session_id": second_id,
        }, first_cookie)
        self.assertEqual(status, 200, page)
        self.assertIn("Seçilen cihaz oturumu kapatıldı", page)
        self.assertEqual(self.exchange("/session", cookie=first_cookie)[0], 204)
        self.assertEqual(self.exchange("/session", cookie=second_cookie)[0], 401)
        self.assertEqual(self.exchange("/session", cookie=other_cookie)[0], 204)

    def test_only_admin_edits_one_cell_and_stale_revision_is_refused(self):
        self.assertEqual(self.exchange("/admin-login", {"username": "test-viewer", "password": self.password})[0], 400)
        _, cookie, csrf = self.login("/admin-login?mode=tablet", {"username": "test-admin", "password": self.password})
        status, page, _ = self.exchange(f"/?mode=tablet&day={self.day}", cookie=cookie)
        self.assertEqual(status, 200)
        self.assertIn('body class="tablet"', page)
        fields = {"csrf": csrf, "day": self.day, "row_id": "mobile-first",
                  "revision": self.revision, "start": "09:00", "end": "16:00"}
        self.assertEqual(self.exchange("/edit", {**fields, "csrf": "wrong"}, cookie)[0], 403)
        status, page, _ = self.exchange("/edit", fields, cookie)
        self.assertEqual(status, 200, page)
        self.assertEqual(self.exchange("/edit", {**fields, "start": "10:00"}, cookie)[0], 400)
        with Store(self.path) as store:
            rows = store.schedule_month(self.month)["entries"]
            self.assertEqual([row["days"][self.day]["start"] for row in rows], ["09:00", "17:00"])
            published = store._setting("published_plans", {})[self.month]["entries"]
            self.assertEqual(published[0]["days"][self.day]["start"], "08:00")
            current = store.schedule_month(self.month)["revision"]
            store.set_period_locked(self.month, True)
        self.assertEqual(self.exchange("/edit", {**fields, "revision": current}, cookie)[0], 400)

    def test_manager_client_is_admin_only_and_preserves_mode_through_logout(self):
        status, page, _ = self.exchange("/?mode=tablet&client=manager")
        self.assertEqual(status, 200)
        self.assertIn("<h1>Vardiya Yönetici</h1>", page)
        self.assertNotIn("Personel girişi", page)
        self.assertIn('action="/admin-login?mode=tablet&client=manager"', page)

        _, cookie, csrf = self.login("/admin-login?mode=tablet&client=manager",
                                    {"username": "test-admin", "password": self.password})
        status, page, _ = self.exchange("/?mode=tablet&client=manager", cookie=cookie)
        self.assertEqual(status, 200)
        self.assertIn("Tek gün düzenle", page)
        self.assertNotIn("Personel girişi", page)
        self.assertIn('action="/logout?mode=tablet&client=manager"', page)

        status, page, header = self.exchange("/logout?mode=tablet&client=manager", {"csrf": csrf}, cookie)
        self.assertEqual(status, 200)
        self.assertIn("<h1>Vardiya Yönetici</h1>", page)
        self.assertNotIn("Personel girişi", page)
        self.assertIn("Max-Age=0", header)
        self.assertIn('action="/admin-login?mode=tablet&client=manager"', page)

    def test_manager_client_discards_employee_session_without_exposing_employee_page(self):
        _, cookie, _ = self.login("/employee-login?mode=phone", {"code": self.token})
        status, page, header = self.exchange("/?mode=tablet&client=manager", cookie=cookie)
        self.assertEqual(status, 200)
        self.assertIn("<h1>Vardiya Yönetici</h1>", page)
        self.assertIn("Yönetici girişi", page)
        self.assertNotIn("Yayımlanan programım", page)
        self.assertNotIn("Personel girişi", page)
        self.assertIn("Max-Age=0", header)
        self.assertEqual(self.exchange("/session", cookie=cookie)[0], 401)

    def test_manager_only_service_enforces_role_without_client_parameter(self):
        _, employee_cookie, _ = self.login("/employee-login", {"code": self.token})
        self.server.manager_only = True
        status, page, header = self.exchange("/", cookie=employee_cookie)
        self.assertEqual(status, 200)
        self.assertIn("Yönetici girişi", page)
        self.assertNotIn("Personel girişi", page)
        self.assertNotIn("Yayımlanan programım", page)
        self.assertIn("Max-Age=0", header)
        self.assertEqual(self.exchange("/session", cookie=employee_cookie)[0], 401)
        self.assertEqual(self.exchange("/employee-login", {"code": self.token})[0], 400)
        _, admin, _ = self.login("/admin-login", {"username": "test-admin", "password": self.password})
        self.assertIn("Tek gün düzenle", self.exchange("/", cookie=admin)[1])

    def test_mobile_config_rejects_non_boolean_manager_only(self):
        config = {"bind": "127.0.0.1", "port": 443, "origin": "https://example.test",
                  "certificate": "cert.pem", "key": "key.pem"}
        mobile_service.validate_config(config)
        mobile_service.validate_config({**config, "manager_only": True})
        for invalid in ("true", 1, None):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                mobile_service.validate_config({**config, "manager_only": invalid})

    def test_employee_sees_old_and_new_published_hours_and_revision_read_state(self):
        _, cookie, csrf = self.login("/employee-login?mode=phone", {"code": self.token})
        with Store(self.path) as store:
            previous_revision = store._setting("published_plans", {})[self.month]["source_revision"]
            status = access_services._plan_version_status(
                store, access_services._token_hash(self.token), self.employee_id,
            )
        self.assertEqual(status["versions"][0]["viewed_revision"], "")
        self.assertEqual(self.exchange("/plan-read", {
            "csrf": csrf, "month": self.month, "revision": previous_revision,
        }, cookie)[0], 200)
        with Store(self.path) as store, store.connection:
            current = store.schedule_month(self.month)
            entries = current["entries"]
            entries[0]["days"][self.day]["start"] = "09:00"
            new_revision = store.save_schedule_month(self.month, entries, current["revision"])
            operations.publish_in_transaction(store, self.month, new_revision)
            status = access_services._plan_version_status(
                store, access_services._token_hash(self.token), self.employee_id,
            )
        self.assertNotEqual(previous_revision, new_revision)
        self.assertEqual(status["versions"][0]["published_revision"], new_revision)
        self.assertEqual(status["versions"][0]["viewed_revision"], previous_revision)
        page = self.exchange("/", cookie=cookie)[1]
        self.assertIn("Programımdaki son değişiklikler", page)
        self.assertIn("<th>Önceki vardiya</th>", page)
        self.assertIn("<th>Yeni yayınlanan vardiya</th>", page)
        self.assertIn("08:00–16:00", page)
        self.assertIn("09:00–16:00", page)
        self.assertIn("Bu yayın sürümünü okudum", page)
        with Store(self.path) as store:
            status = access_services._plan_version_status(
                store, access_services._token_hash(self.token), self.employee_id,
            )
        self.assertEqual(status["versions"][0]["viewed_revision"], previous_revision)
        self.assertEqual(self.exchange("/plan-read", {
            "csrf": csrf, "month": self.month, "revision": previous_revision,
        }, cookie)[0], 400)
        with Store(self.path) as store:
            status = access_services._plan_version_status(
                store, access_services._token_hash(self.token), self.employee_id,
            )
        self.assertEqual(status["versions"][0]["viewed_revision"], previous_revision)
        self.assertEqual(self.exchange("/plan-read", {
            "csrf": csrf, "month": self.month, "revision": new_revision,
        }, cookie)[0], 200)
        with Store(self.path) as store:
            status = access_services._plan_version_status(
                store, access_services._token_hash(self.token), self.employee_id,
            )
        self.assertEqual(status["versions"][0]["viewed_revision"], new_revision)
        self.assertIsNotNone(status["last_seen_at"])

    def test_mobile_diagnostics_separate_service_address_network_and_certificate(self):
        import ipaddress
        from datetime import datetime, timedelta, timezone
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        from cryptography.x509.oid import NameOID

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            config_path = root / "mobile-https.json"
            self.assertEqual(mobile_service.diagnostics(config_path)["service"]["status"], "info")
            key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
            name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")])
            now = datetime.now(timezone.utc).replace(tzinfo=None)
            certificate = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
                .public_key(key.public_key()).serial_number(x509.random_serial_number())
                .not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=30))
                .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]),
                               critical=False).sign(key, hashes.SHA256()))
            (root / "cert.pem").write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
            (root / "key.pem").write_bytes(key.private_bytes(
                serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption(),
            ))
            config_path.write_text(json.dumps({
                "bind": "127.0.0.1", "port": 4443, "origin": "https://127.0.0.1:4443",
                "certificate": "cert.pem", "key": "key.pem",
            }), encoding="utf-8")
            good = mobile_service.diagnostics(config_path)
            self.assertEqual(good["address"]["status"], "ok")
            self.assertEqual(good["certificate"]["status"], "ok")
            self.assertIn("güvenlik duvarı", good["network"]["message"])
            self.assertEqual(good["service"]["status"], "warning")

            config = json.loads(config_path.read_text(encoding="utf-8"))
            config["origin"] = "http://127.0.0.1:4443"
            config["certificate"] = "missing.pem"
            config_path.write_text(json.dumps(config), encoding="utf-8")
            bad = mobile_service.diagnostics(config_path, startup_error="failed")
            self.assertEqual(bad["service"]["status"], "error")
            self.assertEqual(bad["address"]["status"], "error")
            self.assertEqual(bad["certificate"]["status"], "error")
