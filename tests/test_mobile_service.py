import http.client
import json
import os
from pathlib import Path
import re
import secrets
import tempfile
import threading
from datetime import date, timedelta
from html import unescape
from io import BytesIO
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

import access
import access_services
import attendance_snapshot
import mobile_manager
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

    def manager_form(self, cookie, screen, action):
        status, page, _ = self.exchange(screen, cookie=cookie)
        self.assertEqual(status, 200, page)
        form = re.search(r'<form method="post" action="' + re.escape(action) + r'\?[^"]*">(.*?)</form>', page, re.S)
        self.assertIsNotNone(form, page)
        inputs = [dict(re.findall(r'([\w-]+)="([^"]*)"', tag)) for tag in re.findall(r"<input\b[^>]*>", form[1])]
        fields = {item["name"]: unescape(item.get("value", "")) for item in inputs if "name" in item}
        return fields, page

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
                        self._check_browser_manager_workflow(page, browser_context, service.origin)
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

    def _check_browser_manager_workflow(self, page, browser_context, origin):
        from server import create_server
        from openpyxl import load_workbook
        desktop = create_server(self.path, Path(__file__).resolve().parents[1] / "web")
        worker = threading.Thread(target=desktop.serve_forever, daemon=True)
        worker.start()
        connection = http.client.HTTPConnection("127.0.0.1", desktop.server_port, timeout=10)
        try:
            connection.request("POST", "/api/auth/login",
                               json.dumps({"username": "test-admin", "password": self.password}),
                               {"Content-Type": "application/json"})
            response = connection.getresponse()
            response.read()
            self.assertEqual(response.status, 200)
            cookie = response.getheader("Set-Cookie").split(";")[0]

            def desktop_attendance():
                connection.request("GET", "/api/attendance?month=2026-10", headers={"Cookie": cookie})
                response = connection.getresponse()
                self.assertEqual(response.status, 200)
                return json.loads(response.read())["attendance"]

            before = desktop_attendance()
            self.assertEqual(next(r for r in before["rows"] if r["employee_id"] == self.employee_id)["worked_hours"], 8)
            page.set_viewport_size({"width": 360, "height": 800})
            page.goto(origin + "/manager/schedule?month=2026-10&week=2")
            cell = page.locator(f'tr[data-person="{self.employee_id}"] td[data-day="{self.day}"]')
            cell.locator("summary").click()
            cell.locator('input[name="start"]').fill("09:00")
            with page.expect_response(lambda r: "/manager/schedule-cell?" in r.url) as saved:
                cell.get_by_role("button", name="Günü kaydet").click()
            self.assertEqual(saved.value.status, 303)
            page.get_by_role("status").filter(has_text="Vardiya kaydedildi").wait_for()
            after = desktop_attendance()
            self.assertEqual(next(r for r in after["rows"] if r["employee_id"] == self.employee_id)["worked_hours"], 7)
            page.goto(origin + "/manager/attendance?month=2026-10")
            for expected in after["rows"]:
                row = page.locator(f'tr[data-person="{expected["employee_id"]}"]')
                actual = {cell.get_attribute("data-day"): cell.get_attribute("data-code")
                          for cell in row.locator("td[data-day]").all()}
                self.assertEqual(actual, {day: expected["codes"].get(day, "") for day in after["dates"]})
                for key in ("worked_hours", "overtime_hours", "night_hours", "ubgt_hours"):
                    self.assertEqual(float(row.locator(f'[data-total="{key}"]').inner_text()), expected[key])
            with page.expect_download() as downloaded:
                page.get_by_role("link", name="Puantaj Excel dosyasını indir").click()
            with open(downloaded.value.path(), "rb") as stream:
                exported = load_workbook(stream).active
            self.assertIn("Mobil Deneme", str(list(exported.values)))
            page.goto(origin + "/manager/publish?month=2026-10")
            page.get_by_role("checkbox").check()
            with page.expect_response(lambda r: "/manager/publish-plan?" in r.url) as published:
                page.get_by_role("button", name="Onaylanan planı yayımla").click()
            self.assertEqual(published.value.status, 303)
            with Store(self.path) as store:
                self.assertEqual(store._setting("published_plans", {})[self.month]["entries"][0]["days"][self.day]["start"], "09:00")
            page.goto(origin + "/manager/templates?month=2026-10&kind=attendance")
            page.locator('select[name="orientation"]').select_option("portrait")
            with page.expect_response(lambda r: "/manager/template-print?" in r.url) as printed:
                page.get_by_role("button", name="Genel şablonun baskı ayarlarını kaydet").click()
            self.assertEqual(printed.value.status, 303)
            page.get_by_role("status").filter(has_text="baskı ayarları kaydedildi").wait_for()
            self.assertIn("kind=attendance", page.url)
            with page.expect_download() as template_download:
                page.get_by_role("link", name="Excel şablonunu indir", exact=True).click()
            with open(template_download.value.path(), "rb") as stream:
                book = load_workbook(stream)
                self.assertEqual(book.active.page_setup.orientation, "portrait")
                book.close()
            artifacts = os.environ.get("VARDIYA_TEST_ARTIFACT_DIR")
            for label, size in (("phone", {"width": 360, "height": 800}), ("tablet", {"width": 1280, "height": 800})):
                page.set_viewport_size(size)
                for path in mobile_manager.PAGES:
                    page.goto(origin + path + "?month=2026-10&week=2")
                    self.assertEqual(page.get_by_role("heading", level=1).inner_text(), mobile_manager.PAGES[path])
                    self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
                    heights = page.locator("input:not([type=checkbox]):visible, select:visible, button:visible, summary:visible, .check-label:visible").evaluate_all(
                        "nodes => nodes.map(node => node.getBoundingClientRect().height)")
                    self.assertTrue(all(height >= 48 for height in heights))
                    if artifacts:
                        page.screenshot(path=str(Path(artifacts) / f'manager-{label}-{path.rsplit("/", 1)[1]}.png'),
                                        full_page=True)
            page.goto(origin + "/manager/attendance?month=2026-10")
            page.set_viewport_size({"width": 360, "height": 800})
            page.evaluate("document.documentElement.style.fontSize='24px';document.body.style.fontSize='24px'")
            self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
        finally:
            connection.close()
            desktop.shutdown()
            desktop.server_close()
            worker.join(timeout=3)

    def test_manager_publish_rechecks_source_previous_publication_and_employee_view(self):
        _, admin, csrf = self.login("/admin-login", {"username": "test-admin", "password": self.password})
        _, employee, employee_csrf = self.login("/employee-login", {"code": self.token})
        fields, _ = self.manager_form(admin, "/manager/publish?month=" + self.month, "/manager/publish-plan")
        edit = {"csrf": csrf, "day": self.day, "row_id": "mobile-first", "revision": self.revision,
                "kind": "work", "start": "09:00", "end": "16:00", "custom_code": ""}
        self.assertEqual(self.exchange("/manager/schedule-cell", edit, admin)[0], 303)
        self.assertEqual(self.exchange("/manager/publish-plan", fields, admin)[0], 400)
        fields, page = self.manager_form(admin, "/manager/publish?month=" + self.month, "/manager/publish-plan")
        self.assertIn("09:00", page)
        self.assertEqual(self.exchange("/manager/publish-plan", {**fields, "csrf": employee_csrf}, employee)[0], 400)
        self.assertEqual(self.exchange("/manager/publish-plan", {**fields, "csrf": "wrong"}, admin)[0], 403)
        self.assertEqual(self.exchange("/manager/publish-plan", {**fields, "confirm": ""}, admin)[0], 400)
        self.assertEqual(self.exchange("/manager/publish-plan", fields, admin, origin="https://other.invalid")[0], 403)
        with Store(self.path) as store:
            operations.publish_in_transaction(store, self.month, store.schedule_month(self.month)["revision"])
        self.assertEqual(self.exchange("/manager/publish-plan", fields, admin)[0], 400)
        fields, _ = self.manager_form(admin, "/manager/publish?month=" + self.month, "/manager/publish-plan")
        self.assertEqual(self.exchange("/manager/publish-plan", fields, admin)[0], 303)
        self.assertIn("09:00", self.exchange("/", cookie=employee)[1])
        with Store(self.path) as store:
            self.assertEqual(store._setting("published_plans", {})[self.month]["source_revision"], fields["revision"])

    def test_manager_publish_requires_current_explicit_retention(self):
        _, admin, _ = self.login("/admin-login", {"username": "test-admin", "password": self.password})
        plans = {f"{year}-{month:02d}": {"at": f"{year}-{month:02d}-01T00:00:00+00:00", "entries": []}
                 for year in (2024, 2025) for month in range(1, 13)}
        with Store(self.path) as store, store.connection:
            store._write_setting("published_plans", plans)
        fields, page = self.manager_form(admin, "/manager/publish?month=" + self.month, "/manager/publish-plan")
        self.assertIn("2024-01", page)
        self.assertEqual(self.exchange("/manager/publish-plan", {**fields, "retention": "null"}, admin)[0], 400)
        with Store(self.path) as store, store.connection:
            plans["2024-02"]["at"] = "2025-02-01T00:00:00+00:00"
            store._write_setting("published_plans", plans)
        self.assertEqual(self.exchange("/manager/publish-plan", fields, admin)[0], 400)
        fields, _ = self.manager_form(admin, "/manager/publish?month=" + self.month, "/manager/publish-plan")
        self.assertEqual(self.exchange("/manager/publish-plan", fields, admin)[0], 303)
        with Store(self.path) as store:
            saved = store._setting("published_plans", {})
            self.assertEqual(len(saved), 24)
            self.assertNotIn("2024-01", saved)
            self.assertIn(self.month, saved)
            self.assertEqual(store.schedule_month(self.month)["revision"], self.revision)

    def test_manager_archive_compares_records_and_requires_fresh_confirmed_lock(self):
        _, admin, csrf = self.login("/admin-login", {"username": "test-admin", "password": self.password})
        edit = {"csrf": csrf, "day": self.day, "row_id": "mobile-first", "revision": self.revision,
                "kind": "work", "start": "09:00", "end": "16:00", "custom_code": ""}
        self.assertEqual(self.exchange("/manager/schedule-cell", edit, admin)[0], 303)
        route = f"/manager/archive?month={self.month}&kind=schedule&revision={self.revision}"
        fields, page = self.manager_form(admin, route, "/manager/period-lock")
        self.assertIn("09:00", page)
        self.assertIn("08:00", page)
        self.assertIn("Tam kayıt ayrıntısı", page)
        self.assertEqual(self.exchange("/manager/period-lock", {**fields, "confirm": ""}, admin)[0], 400)
        self.assertEqual(self.exchange("/manager/period-lock", fields, admin)[0], 303)
        self.assertEqual(self.exchange("/manager/period-lock", fields, admin)[0], 400)
        with Store(self.path) as store:
            self.assertIn(self.month, store.locked_periods())
            edit["revision"] = store.schedule_month(self.month)["revision"]
        self.assertEqual(self.exchange("/manager/schedule-cell", edit, admin)[0], 400)
        fields, _ = self.manager_form(admin, "/manager/archive?month=" + self.month, "/manager/period-lock")
        fields["reason"] = ""
        self.assertEqual(self.exchange("/manager/period-lock", fields, admin)[0], 400)
        self.assertEqual(self.exchange("/manager/period-lock", {**fields, "reason": "Sentetik kontrol"}, admin)[0], 303)
        with Store(self.path) as store:
            self.assertNotIn(self.month, store.locked_periods())

    def test_manager_template_settings_preserve_other_settings_and_reject_stale_write(self):
        from openpyxl import load_workbook
        _, admin, _ = self.login("/admin-login", {"username": "test-admin", "password": self.password})
        with Store(self.path) as store:
            settings = store.workbook_settings()
            settings["sheets"]["schedule:template:4"] = {
                "cells": {}, "hide_notes": False, "zoom": 55, "page_setup": {"header_text": "Sentetik başlık"}}
            settings["sheets"][f"schedule:{self.month}:4"] = {
                "cells": {}, "hide_notes": False, "zoom": 55, "page_setup": {"orientation": "landscape"}}
            store.save_workbook_settings(settings)
        fields, page = self.manager_form(admin, "/manager/templates?month=2027-02&week=4", "/manager/template-print")
        self.assertIn("Genel şablon", page)
        fields.update(orientation="portrait", paper="A5", fit_width="1", fit_height="0")
        self.assertEqual(self.exchange("/manager/template-print", fields, admin)[0], 303)
        self.assertEqual(self.exchange("/manager/template-print", fields, admin)[0], 400)
        with Store(self.path) as store:
            saved = store.workbook_settings()["sheets"]
            self.assertEqual(saved[f"schedule:{self.month}:4"], settings["sheets"][f"schedule:{self.month}:4"])
            self.assertEqual(saved["schedule:template:4"]["page_setup"]["header_text"], "Sentetik başlık")
            data, _ = mobile_manager.template_excel(store, "schedule", "2027-02", 4)
        book = load_workbook(BytesIO(data))
        self.addCleanup(book.close)
        self.assertEqual(book.active.page_setup.orientation, "portrait")
        self.assertEqual(book.active.page_setup.paperSize, 11)
        self.assertEqual(book.active.page_setup.fitToWidth, 1)
        self.assertEqual(book.active.page_setup.fitToHeight, 0)

    def test_manager_new_actions_recheck_authorization_and_fail_on_backup_error(self):
        original_session = mobile_service.MobileHandler._session
        with Store(self.path) as store:
            store.save_user("backup-admin", self.password, "admin")
        for screen, action in (("publish", "publish-plan"), ("archive", "period-lock"), ("templates", "template-print")):
            with self.subTest(action=action):
                with Store(self.path) as store:
                    store.save_user("test-admin", self.password, "admin")
                _, admin, _ = self.login("/admin-login", {"username": "test-admin", "password": self.password})
                fields, _ = self.manager_form(admin, f"/manager/{screen}?month={self.month}", "/manager/" + action)
                if action == "period-lock":
                    fields["reason"] = "Sentetik deneme"
                if action == "template-print":
                    fields.update(orientation="portrait", paper="A4", fit_width="1", fit_height="1")
                with patch.object(Store, "_backup_before_change", side_effect=OSError("synthetic backup failure")):
                    with self.assertLogs("mobile_service", level="ERROR"):
                        self.assertEqual(self.exchange("/manager/" + action, fields, admin)[0], 503)

                def revoke(handler, store):
                    result = original_session(handler, store)
                    store.save_user("test-admin", self.password, "viewer")
                    return result

                with patch.object(mobile_service.MobileHandler, "_session", revoke):
                    self.assertEqual(self.exchange("/manager/" + action, fields, admin)[0], 400)
                with Store(self.path) as store:
                    self.assertEqual(next(user for user in store._user_records() if user["username"] == "test-admin")["role"], "viewer")
                    self.assertEqual(store.schedule_month(self.month)["revision"], self.revision)
                    self.assertNotIn(self.month, store.locked_periods())
                    self.assertNotEqual(store.workbook_settings().get("sheets", {}).get("schedule:template:0", {})
                                        .get("page_setup", {}).get("orientation"), "portrait")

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
        self.assertIn('body class="tablet manager"', page)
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

    def test_weekly_cell_and_monthly_attendance_share_desktop_results(self):
        from server import ScheduleRequestHandler
        _, cookie, csrf = self.login("/admin-login", {"username": "test-admin", "password": self.password})
        path = "/manager/schedule?month=2026-10&week=2"
        status, page, _ = self.exchange(path, cookie=cookie)
        self.assertEqual(status, 200)
        self.assertIn('data-day="2026-10-12"', page)
        self.assertIn("08:00–16:00", page)
        fields = {"csrf": csrf, "day": self.day, "row_id": "mobile-first", "revision": self.revision,
                  "kind": "work", "start": "09:00", "end": "16:00", "custom_code": ""}
        status, _, _ = self.exchange("/manager/schedule-cell?month=2026-10&week=2", fields, cookie)
        self.assertEqual(status, 303)
        with Store(self.path) as store:
            desktop = ScheduleRequestHandler._attendance_for(None, store, self.month)[0]
            mobile = attendance_snapshot.calculate(store, self.month)[0]
            self.assertEqual(desktop, mobile)
            row = next(r for r in desktop["rows"] if r["employee_id"] == self.employee_id)
            self.assertEqual(row["worked_hours"], 7)
            self.assertEqual(row["codes"][self.day], "X")
            self.assertEqual(store._setting("published_plans", {})[self.month]["entries"][0]["days"][self.day]["start"],
                             "08:00")
            revision = store.schedule_month(self.month)["revision"]
        status, page, _ = self.exchange("/manager/attendance?month=2026-10", cookie=cookie)
        self.assertEqual(status, 200)
        self.assertIn('data-total="worked_hours">7.0</td>', page)
        self.assertIn('data-day="2026-10-12" data-code="X"', page)
        self.assertEqual(self.exchange("/manager/schedule-cell", fields, cookie)[0], 400)
        fields.update(day="2026-10-13", revision=revision, kind="sick_leave", start="", end="")
        self.assertEqual(self.exchange("/manager/schedule-cell", fields, cookie)[0], 303)
        with Store(self.path) as store:
            row = next(r for r in attendance_snapshot.calculate(store, self.month)[0]["rows"]
                       if r["employee_id"] == self.employee_id)
            self.assertEqual(row["codes"]["2026-10-13"], "R")
            self.assertEqual(row["worked_hours"], 7)

    def test_manager_cells_keep_authorization_backups_locks_and_overlaps(self):
        _, cookie, csrf = self.login("/admin-login", {"username": "test-admin", "password": self.password})
        _, employee_cookie, employee_csrf = self.login("/employee-login", {"code": self.token})
        fields = {"csrf": csrf, "day": self.day, "row_id": "mobile-first", "revision": self.revision,
                  "kind": "work", "start": "09:00", "end": "16:00", "custom_code": ""}
        route = "/manager/schedule-cell"
        for path in (*mobile_manager.PAGES, mobile_manager.EXPORT):
            self.assertEqual(self.exchange(path + "?month=2026-10")[0], 403)
            self.assertEqual(self.exchange(path + "?month=2026-10", cookie=employee_cookie)[0], 403)
        self.assertEqual(self.exchange(route, {**fields, "csrf": employee_csrf}, employee_cookie)[0], 400)
        self.assertEqual(self.exchange(route, {**fields, "csrf": "wrong"}, cookie)[0], 403)
        self.assertEqual(self.exchange(route, fields, cookie, origin="https://other.invalid")[0], 403)
        with patch.object(Store, "_backup_before_change", side_effect=OSError("synthetic backup failure")):
            with self.assertLogs("mobile_service", level="ERROR"):
                self.assertEqual(self.exchange(route, fields, cookie)[0], 503)
        with Store(self.path) as store:
            self.assertEqual(store.schedule_month(self.month)["revision"], self.revision)
            store.set_period_locked(self.month, True)
        self.assertEqual(self.exchange(route, fields, cookie)[0], 400)
        with Store(self.path) as store:
            store.set_period_locked(self.month, False)
            data = store.schedule_month(self.month)
            data["entries"].append({"row_id": "other-section", "employee_id": self.employee_id,
                                    "section": "TEMİZLİK",
                                    "days": {self.day: {"kind": "work", "start": "16:00", "end": "18:00"}}})
            fields["revision"] = store.save_schedule_month(self.month, data["entries"], data["revision"])
        self.assertEqual(self.exchange(route, {**fields, "end": "17:00"}, cookie)[0], 400)
        original = Store._backup_before_change

        def revoke_during_backup(store):
            original(store)
            store.save_user("backup-admin", self.password, "admin")
            store.save_user("test-admin", "", "viewer")

        with patch.object(Store, "_backup_before_change", revoke_during_backup):
            self.assertEqual(self.exchange(route, fields, cookie)[0], 400)
        with Store(self.path) as store:
            self.assertEqual(store.schedule_month(self.month)["revision"], fields["revision"])
        self.assertEqual(self.exchange("/manager/attendance?month=2026-10", cookie=cookie)[0], 403)

    def test_attendance_override_is_atomic_and_excel_preserves_template(self):
        from io import BytesIO
        from openpyxl import load_workbook
        _, cookie, csrf = self.login("/admin-login", {"username": "test-admin", "password": self.password})
        with Store(self.path) as store:
            original = store.attendance_month(self.month)
        fields = {"csrf": csrf, "day": self.day, "employee_id": self.employee_id,
                  "revision": original["revision"], "code": "R", "action": "save"}
        route = "/manager/attendance-cell"
        self.assertEqual(self.exchange(route, fields, cookie)[0], 303)
        with Store(self.path) as store:
            saved = store.attendance_month(self.month)
            self.assertEqual(saved["overrides"][self.day][str(self.employee_id)], "R")
            self.assertEqual(saved["deductions"], original["deductions"])
            result = attendance_snapshot.calculate(store, self.month)[0]
            content, filename = mobile_manager.attendance_excel(store, self.month)
            self.assertEqual(filename, "PUANTAJ_2026-10.xlsx")
            with tempfile.TemporaryDirectory() as folder:
                reference = Path(folder) / "desktop.xlsx"
                scheduling.export_attendance_xlsx(reference, self.month, result,
                    scheduling.repair_workbook_settings(store.workbook_settings()))
                expected = load_workbook(reference).active
            actual = load_workbook(BytesIO(content)).active
            self.assertEqual(list(actual.values), list(expected.values))
            self.assertEqual(str(actual.page_setup), str(expected.page_setup))
        self.assertEqual(self.exchange(route, fields, cookie)[0], 400)
        self.assertEqual(self.exchange(route, {**fields, "revision": saved["revision"], "action": "automatic"}, cookie)[0], 303)
        with Store(self.path) as store:
            self.assertNotIn(self.day, store.attendance_month(self.month)["overrides"])

    def test_mobile_overnight_change_cannot_enter_a_locked_next_month(self):
        _, cookie, csrf = self.login("/admin-login", {"username": "test-admin", "password": self.password})
        with Store(self.path) as store:
            store.set_period_locked("2026-11", True)
        fields = {"csrf": csrf, "day": "2026-10-31", "row_id": "mobile-first", "revision": self.revision,
                  "kind": "work", "start": "22:00", "end": "06:00", "custom_code": ""}
        self.assertEqual(self.exchange("/manager/schedule-cell", fields, cookie)[0], 400)
        with Store(self.path) as store:
            self.assertEqual(store.schedule_month(self.month)["revision"], self.revision)

    def test_mobile_task_checklist_requires_current_state_and_receipt(self):
        _, cookie, csrf = self.login("/admin-login", {"username": "test-admin", "password": self.password})
        with Store(self.path) as store:
            note = store.add_handover_note({
                "kind": "task", "date": self.day, "section": "MARKET", "shift": "Sabah",
                "assignee_id": self.employee_id, "due_date": self.day, "text": "Kontrol",
                "checklist": ["Sentetik adım"],
            })
        fields = {"csrf": csrf, "id": note["id"]}
        route = "/manager/task-state"
        self.assertEqual(self.exchange(route, {**fields, "action": "claimed"}, cookie)[0], 303)
        self.assertEqual(self.exchange(route, {**fields, "action": "completed"}, cookie)[0], 400)
        step = {**fields, "action": "check", "index": "0", "expected": "0"}
        self.assertEqual(self.exchange(route, step, cookie)[0], 303)
        self.assertEqual(self.exchange(route, step, cookie)[0], 400)
        self.assertEqual(self.exchange(route, {**fields, "action": "completed"}, cookie)[0], 400)
        self.assertEqual(self.exchange(route, {**fields, "action": "receive"}, cookie)[0], 303)
        self.assertEqual(self.exchange(route, {**fields, "action": "completed"}, cookie)[0], 303)
        with Store(self.path) as store:
            saved = store.handover_notes()[0]
            self.assertEqual(saved["status"], "completed")
            self.assertEqual(saved["received_by"], "test-admin")

    def test_manager_add_person_schedule_row_and_task_state_use_domain_rules(self):
        _, cookie, csrf = self.login("/admin-login", {"username": "test-admin", "password": self.password})
        self.assertEqual(self.exchange("/manager/people-add", {"csrf": csrf, "name": "Yeni Sentetik"}, cookie)[0], 303)
        with Store(self.path) as store:
            person = next(p for p in store.people() if p["name"] == "Yeni Sentetik")
        row = {"csrf": csrf, "month": self.month, "revision": self.revision,
               "employee_id": person["id"], "section": "MARKET"}
        self.assertEqual(self.exchange("/manager/schedule-row", row, cookie)[0], 303)
        with Store(self.path) as store:
            saved = store.schedule_month(self.month)
            self.assertIn(person["id"], [e["employee_id"] for e in saved["entries"]])
        task = {"csrf": csrf, "date": self.day, "section": "MARKET", "shift": "Sabah",
                "assignee_id": person["id"], "due_date": self.day, "text": "Sentetik raf kontrolü"}
        self.assertEqual(self.exchange("/manager/task-add", task, cookie)[0], 303)
        with Store(self.path) as store:
            note = store.handover_notes()[0]
        state = {"csrf": csrf, "id": note["id"], "action": "completed"}
        self.assertEqual(self.exchange("/manager/task-state", state, cookie)[0], 400)
        self.assertEqual(self.exchange("/manager/task-state", {**state, "action": "claimed"}, cookie)[0], 303)
        self.assertEqual(self.exchange("/manager/task-state", state, cookie)[0], 303)
        with Store(self.path) as store:
            self.assertEqual(store.handover_notes()[0]["status"], "completed")
        for path in ("/manager/people", "/manager/tasks"):
            status, page, _ = self.exchange(path + "?month=2026-10", cookie=cookie)
            self.assertEqual(status, 200)
            self.assertIn("Yeni Sentetik", page)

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
